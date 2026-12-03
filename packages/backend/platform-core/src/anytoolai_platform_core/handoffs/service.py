from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta

from anytoolai_platform_core.common.errors import PlatformError
from anytoolai_platform_core.common.hashing import digest_parts
from anytoolai_platform_core.common.ids import new_id
from anytoolai_platform_core.common.time import utc_now
from anytoolai_platform_core.config.registry import ConfigRegistry
from anytoolai_platform_core.events.emitter import EventEmitter
from anytoolai_platform_core.handoffs.events import emit_handoff_event
from anytoolai_platform_core.handoffs.locks import acquire_handoff_lifecycle_lock
from anytoolai_platform_core.handoffs.models import (
    AcceptHandoffCommand,
    CreateHandoffCommand,
    HandoffAccepted,
    HandoffCreated,
    HandoffPreview,
    HandoffRecord,
    HandoffStartPolicy,
    HandoffStatus,
)
from anytoolai_platform_core.handoffs.payloads import (
    HandoffPayloadBuilder,
    HandoffPayloadError,
    HandoffTargetSchemaError,
)
from anytoolai_platform_core.handoffs.repository import HandoffRepository
from anytoolai_platform_core.handoffs.tokens import HandoffTokenService
from anytoolai_platform_core.identity.repository import GuestIdentityRepository
from anytoolai_platform_core.quotas.execution_repository import ExecutionReservationRepository
from anytoolai_platform_core.quotas.models import ExecutionOwner, ExecutionOwnerKind, PaidAllowance
from anytoolai_platform_core.quotas.service import QUOTA_CAPACITY_RESERVED
from anytoolai_platform_core.scenarios.repository import ScenarioSessionRepository
from anytoolai_platform_core.scenarios.runtime_scope import is_public_runtime_session
from anytoolai_platform_core.scenarios.service import (
    IdempotencyKeyConflictError,
    ScenarioRuntimeService,
    compute_idempotency_request_hash,
)
from anytoolai_platform_core.workflows.models import JobConsumptionMode
from anytoolai_platform_core.workflows.repository import JobRepository

DEFAULT_TOKEN_TTL = timedelta(minutes=30)
MAX_ERROR_CODE_LENGTH = 128


class HandoffNotFoundError(PlatformError):
    def __init__(self) -> None:
        super().__init__("handoff_not_found", "Handoff not found.")


class HandoffSourceInvalidError(PlatformError):
    def __init__(self) -> None:
        super().__init__("handoff_source_invalid", "Handoff source is not available.")


class HandoffTargetSchemaInvalidError(PlatformError):
    def __init__(self) -> None:
        super().__init__(
            "handoff_target_schema_invalid",
            "Handoff target configuration is unavailable.",
        )


class HandoffExpiredError(PlatformError):
    def __init__(self) -> None:
        super().__init__("handoff_expired", "Handoff has expired.")


class HandoffNotActionableError(PlatformError):
    def __init__(self, code: str = "handoff_not_actionable") -> None:
        messages = {
            "handoff_already_accepted": "Handoff has already been accepted.",
            "handoff_declined": "Handoff has been declined.",
            "handoff_failed": "Handoff is unavailable.",
            "handoff_not_actionable": "Handoff is not actionable.",
        }
        super().__init__(code, messages[code])


class HandoffAcceptanceExecutionError(RuntimeError):
    def __init__(self, handoff_id: str, error_code: str) -> None:
        super().__init__("handoff acceptance failed")
        self.handoff_id = handoff_id
        self.error_code = error_code


class HandoffService:
    def __init__(
        self,
        *,
        config_registry: ConfigRegistry,
        repository: HandoffRepository,
        payload_builder: HandoffPayloadBuilder,
        scenario_runtime: ScenarioRuntimeService,
        scenario_repository: ScenarioSessionRepository,
        guest_repository: GuestIdentityRepository,
        event_emitter: EventEmitter,
        clock: Callable[[], datetime] | None = None,
        token_ttl: timedelta = DEFAULT_TOKEN_TTL,
        token_service: HandoffTokenService | None = None,
    ) -> None:
        self._registry = config_registry
        self._repository = repository
        self._payload_builder = payload_builder
        self._scenario_runtime = scenario_runtime
        self._scenarios = scenario_repository
        self._guests = guest_repository
        self._events = event_emitter
        self._clock = clock or utc_now
        self._token_ttl = token_ttl
        self._token_service = token_service or HandoffTokenService()

    def create_handoff(self, command: CreateHandoffCommand) -> HandoffCreated:
        definition = self._registry.get_handoff(command.handoff_definition_id)
        if definition is None:
            raise HandoffNotFoundError()
        try:
            built = self._payload_builder.build(
                definition=definition,
                tenant_id=command.tenant_id,
                region=command.region,
                source_scenario_session_id=command.source_scenario_session_id,
                source_artifact_id=command.source_artifact_id,
            )
        except HandoffTargetSchemaError as exc:
            raise HandoffTargetSchemaInvalidError() from exc
        except HandoffPayloadError as exc:
            raise HandoffSourceInvalidError() from exc
        if not is_public_runtime_session(built.source_session):
            raise HandoffSourceInvalidError()
        now = self._clock()
        token = self._token_service.generate()
        record = self._repository.create(
            HandoffRecord(
                handoff_definition_id=definition.handoff_id,
                tenant_id=command.tenant_id,
                region=command.region,
                token_hash=self._token_service.hash(token),
                source_product_id=built.source_session.product_id,
                source_frontend_id=built.source_session.frontend_id,
                source_scenario_id=built.source_session.scenario_id,
                source_scenario_session_id=built.source_session.id,
                source_job_id=built.source_job.id,
                source_artifact_id=command.source_artifact_id,
                target_product_id=definition.target_product_id,
                target_frontend_id=definition.target_frontend_id,
                target_scenario_id=definition.target_scenario_id,
                scenario_chain_id=built.source_session.scenario_chain_id or built.source_session.id,
                created_by_guest_id=built.source_session.guest_id,
                consent_required=definition.consent_required,
                target_start_policy=definition.target_start_policy,
                context_payload=built.context_payload,
                preview_payload=built.preview_payload,
                created_at=now,
                updated_at=now,
                expires_at=now + self._token_ttl,
            )
        )
        self._emit("handoff.created", record)
        return HandoffCreated(preview=self.build_safe_preview(record), handoff_token=token)

    def get_by_id(self, handoff_id: str, *, tenant_id: str, region: str) -> HandoffRecord:
        record = self._repository.get_by_id(handoff_id, tenant_id=tenant_id, region=region)
        if record is None:
            raise HandoffNotFoundError()
        return record

    def get_preview(self, token: str, *, tenant_id: str, region: str) -> HandoffPreview:
        record = self._by_token(token, tenant_id=tenant_id, region=region)
        now = self._clock()
        record = self.expire(record, now=now)
        if _token_is_expired(record, now):
            return self.build_safe_preview(record, redact_expired_token=True)
        if record.status is HandoffStatus.created:
            now = self._clock()
            transition = self._repository.mark_viewed(
                record.id,
                now,
                tenant_id=record.tenant_id,
                region=record.region,
            )
            record = transition.record
            if transition.changed:
                self._emit("handoff.viewed", record)
            else:
                record = self.expire(record, now=now)
                if _token_is_expired(record, now):
                    return self.build_safe_preview(record, redact_expired_token=True)
        return self.build_safe_preview(record)

    def product_ids_by_token(self, token: str, *, tenant_id: str, region: str) -> tuple[str, str]:
        record = self._by_token(token, tenant_id=tenant_id, region=region)
        return record.source_product_id, record.target_product_id

    def accept(
        self,
        token: str,
        command: AcceptHandoffCommand,
        *,
        execution_owner: ExecutionOwner | None = None,
        paid_allowance: PaidAllowance | None = None,
    ) -> HandoffAccepted:
        record = self._by_token(token, tenant_id=command.tenant_id, region=command.region)
        effective_guest_id = self._accepting_guest_id(record, command, execution_owner)
        # Accepted consent replays its original linkage, even after token TTL or allowance change.
        if record.status in {HandoffStatus.accepted, HandoffStatus.consumed}:
            self._require_replay_owner(record, execution_owner, effective_guest_id)
            return HandoffAccepted(preview=self.build_safe_preview(record), is_replay=True)
        now = self._clock()
        record = self.expire(record, now=now)
        if _token_is_expired(record, now):
            raise HandoffExpiredError()
        if record.status not in {HandoffStatus.created, HandoffStatus.viewed}:
            raise _terminal_error(record.status)
        if (
            effective_guest_id is not None
            and self._guests.get(
                effective_guest_id,
                tenant_id=command.tenant_id,
                region=command.region,
            )
            is None
        ):
            raise HandoffSourceInvalidError()
        now = self._clock()
        claimed = self._repository.claim_accept(
            record.id,
            now,
            tenant_id=command.tenant_id,
            region=command.region,
            accepted_by_guest_id=effective_guest_id,
            accepted_from_frontend_instance_id=command.source_frontend_instance_id,
        )
        if claimed is None:
            current = self.get_by_id(record.id, tenant_id=command.tenant_id, region=command.region)
            current = self.expire(current, now=now)
            if _token_is_expired(current, now):
                raise HandoffExpiredError()
            if current.error_code is not None:
                raise HandoffNotActionableError("handoff_failed")
            raise _terminal_error(current.status)
        target_session_id = new_id("scenario_session")
        try:
            self._emit(
                "handoff.accepted",
                claimed,
                scenario_session_id=target_session_id,
                properties={"target_start_policy": claimed.target_start_policy.value},
            )
            source_session = self._scenarios.get_in_scope(
                claimed.source_scenario_session_id,
                tenant_id=claimed.tenant_id,
                region=claimed.region,
            )
            if source_session is None:
                raise HandoffAcceptanceExecutionError(claimed.id, "handoff_source_invalid")
            linked = self._scenario_runtime.create_linked_session(
                tenant_id=claimed.tenant_id,
                region=claimed.region,
                product_id=claimed.target_product_id,
                scenario_id=claimed.target_scenario_id,
                frontend_id=claimed.target_frontend_id,
                input_payload=claimed.context_payload,
                scenario_session_id=target_session_id,
                scenario_chain_id=claimed.scenario_chain_id,
                parent_scenario_session_id=claimed.source_scenario_session_id,
                handoff_id=claimed.id,
                source_artifact_id=claimed.source_artifact_id,
                guest_id=effective_guest_id,
                user_id=source_session.user_id,
                source_frontend_instance_id=command.source_frontend_instance_id,
                queue_workflow=claimed.target_start_policy is HandoffStartPolicy.immediate,
                execution_owner=execution_owner,
                paid_allowance=paid_allowance,
            )
            attached = self._repository.attach_target(
                claimed.id,
                tenant_id=claimed.tenant_id,
                region=claimed.region,
                target_scenario_session_id=linked.session.id,
                target_job_id=None if linked.job is None else linked.job.id,
                now=self._clock(),
            )
            if linked.job is not None:
                transition = self._repository.consume(
                    attached.id,
                    tenant_id=attached.tenant_id,
                    region=attached.region,
                    target_job_id=linked.job.id,
                    now=self._clock(),
                )
                attached = transition.record
                if transition.changed:
                    self._emit(
                        "handoff.consumed",
                        attached,
                        scenario_session_id=linked.session.id,
                        job_id=linked.job.id,
                    )
        except HandoffAcceptanceExecutionError:
            raise
        except Exception as exc:
            error_code = (
                exc.code
                if isinstance(exc, PlatformError)
                and exc.code in {"quota_exhausted", QUOTA_CAPACITY_RESERVED}
                else "handoff_acceptance_failed"
            )
            raise HandoffAcceptanceExecutionError(claimed.id, error_code) from exc
        return HandoffAccepted(preview=self.build_safe_preview(attached))

    @staticmethod
    def _accepting_guest_id(
        record: HandoffRecord,
        command: AcceptHandoffCommand,
        owner: ExecutionOwner | None,
    ) -> str | None:
        if owner is not None and (owner.tenant_id, owner.region) != (
            command.tenant_id,
            command.region,
        ):
            raise HandoffSourceInvalidError()
        if owner is not None and owner.owner_kind is ExecutionOwnerKind.portal_user:
            return None
        guest_id = command.guest_id or record.created_by_guest_id
        if owner is not None and owner.owner_id != guest_id:
            raise HandoffSourceInvalidError()
        return guest_id

    def _require_replay_owner(
        self,
        record: HandoffRecord,
        owner: ExecutionOwner | None,
        guest_id: str | None,
    ) -> None:
        if record.target_scenario_session_id is None:
            raise RuntimeError("accepted handoff has no target session")
        target = self._scenarios.get_in_scope(
            record.target_scenario_session_id, tenant_id=record.tenant_id, region=record.region
        )
        if target is None:
            raise RuntimeError("accepted handoff lost its target session")
        reservation = (
            None
            if record.target_job_id is None
            else ExecutionReservationRepository(self._repository.session).get_by_job(
                record.target_job_id
            )
        )
        if record.target_job_id is not None:
            job = JobRepository(self._repository.session).get(record.target_job_id)
            if job is None or (
                job.consumption_mode is JobConsumptionMode.reserved and reservation is None
            ):
                raise RuntimeError("accepted handoff lost its job/reservation linkage")
        if reservation is not None:
            effective_owner = owner
            if effective_owner is None and guest_id is not None:
                effective_owner = ExecutionOwner(
                    record.tenant_id, record.region, ExecutionOwnerKind.guest, guest_id
                )
            if reservation.owner != effective_owner:
                raise HandoffSourceInvalidError()
            request_hash = digest_parts(
                compute_idempotency_request_hash(
                    tenant_id=record.tenant_id,
                    region=record.region,
                    product_id=record.target_product_id,
                    scenario_id=record.target_scenario_id,
                    frontend_id=record.target_frontend_id,
                    guest_id=target.guest_id,
                    user_id=None
                    if reservation.owner.owner_kind is ExecutionOwnerKind.portal_user
                    else target.user_id,
                    input_payload=record.context_payload,
                ),
                record.id,
            )
            if reservation.request_hash != request_hash:
                raise IdempotencyKeyConflictError()
            return
        stored_owner = target.metadata.get("execution_owner")
        if stored_owner is not None:
            if owner is None or asdict(owner) != stored_owner:
                raise HandoffSourceInvalidError()
        elif (
            owner is not None and owner.owner_kind is ExecutionOwnerKind.portal_user
        ) or record.accepted_by_guest_id != guest_id:
            raise HandoffSourceInvalidError()

    def decline(self, token: str, *, tenant_id: str, region: str) -> HandoffPreview:
        now = self._clock()
        record = self.expire(
            self._by_token(token, tenant_id=tenant_id, region=region),
            now=now,
        )
        if _token_is_expired(record, now):
            raise HandoffExpiredError()
        now = self._clock()
        transition = self._repository.decline(
            record.id,
            now,
            tenant_id=record.tenant_id,
            region=record.region,
        )
        if not transition.changed:
            current = self.expire(transition.record, now=now)
            if _token_is_expired(current, now):
                raise HandoffExpiredError()
            if current.error_code is not None:
                raise HandoffNotActionableError("handoff_failed")
            raise _terminal_error(current.status)
        self._emit("handoff.declined", transition.record)
        return self.build_safe_preview(transition.record)

    def expire(self, record: HandoffRecord, *, now: datetime | None = None) -> HandoffRecord:
        acquire_handoff_lifecycle_lock(self._repository.session, record.id)
        current = self._repository.get_by_id(
            record.id,
            tenant_id=record.tenant_id,
            region=record.region,
        )
        if current is None:
            raise HandoffNotFoundError()
        effective_now = self._clock() if now is None else now
        transition = self._repository.expire_if_due(
            current.id,
            effective_now,
            tenant_id=current.tenant_id,
            region=current.region,
        )
        if transition.changed:
            self._emit("handoff.expired", transition.record)
        return transition.record

    def consume(
        self,
        handoff_id: str,
        target_job_id: str,
        *,
        tenant_id: str,
        region: str,
    ) -> HandoffRecord:
        transition = self._repository.consume(
            handoff_id,
            tenant_id=tenant_id,
            region=region,
            target_job_id=target_job_id,
            now=self._clock(),
        )
        if not transition.changed:
            raise _terminal_error(transition.record.status)
        self._emit(
            "handoff.consumed",
            transition.record,
            scenario_session_id=transition.record.target_scenario_session_id,
            job_id=target_job_id,
        )
        return transition.record

    def mark_failed(
        self,
        handoff_id: str,
        *,
        tenant_id: str,
        region: str,
        error_code: str,
    ) -> HandoffRecord:
        record = self.get_by_id(handoff_id, tenant_id=tenant_id, region=region)
        safe_error_code = _safe_error_code(error_code)
        transition = self._repository.mark_failed(
            record.id,
            tenant_id=tenant_id,
            region=region,
            error_code=safe_error_code,
            now=self._clock(),
        )
        if transition.changed:
            self._emit(
                "handoff.failed",
                transition.record,
                properties={"error_code": safe_error_code},
            )
        return transition.record

    def build_safe_preview(
        self,
        record: HandoffRecord,
        *,
        redact_expired_token: bool = False,
    ) -> HandoffPreview:
        source = self._registry.get_product(record.source_product_id)
        target = self._registry.get_product(record.target_product_id)
        if source is None or target is None:
            raise RuntimeError("handoff product config is unavailable")
        return HandoffPreview(
            handoff_id=record.id,
            status=HandoffStatus.expired if redact_expired_token else record.status,
            source_product_id=source.product_id,
            source_product_display_name=source.display_name,
            target_product_id=target.product_id,
            target_product_display_name=target.display_name,
            target_scenario_id=record.target_scenario_id,
            preview=(
                {} if redact_expired_token else self._payload_builder.preview_for_record(record)
            ),
            expires_at=record.expires_at,
            target_scenario_session_id=(
                None if redact_expired_token else record.target_scenario_session_id
            ),
            target_job_id=None if redact_expired_token else record.target_job_id,
        )

    def _by_token(self, token: str, *, tenant_id: str, region: str) -> HandoffRecord:
        record = self._repository.get_by_token_hash(
            self._token_service.hash(token), tenant_id=tenant_id, region=region
        )
        if record is None:
            raise HandoffNotFoundError()
        acquire_handoff_lifecycle_lock(self._repository.session, record.id)
        locked_record = self._repository.get_by_id(
            record.id,
            tenant_id=tenant_id,
            region=region,
        )
        if locked_record is None:
            raise HandoffNotFoundError()
        source_session = self._scenarios.get_in_scope(
            locked_record.source_scenario_session_id,
            tenant_id=tenant_id,
            region=region,
        )
        if source_session is None or not is_public_runtime_session(source_session):
            raise HandoffNotFoundError()
        return locked_record

    def _emit(
        self,
        event_type: str,
        record: HandoffRecord,
        *,
        scenario_session_id: str | None = None,
        job_id: str | None = None,
        properties: dict[str, object] | None = None,
    ) -> None:
        emit_handoff_event(
            self._events,
            event_type,
            record,
            scenario_session_id=scenario_session_id,
            job_id=job_id,
            properties=properties,
        )


def _terminal_error(status: HandoffStatus) -> PlatformError:
    if status is HandoffStatus.expired:
        return HandoffExpiredError()
    if status in {HandoffStatus.accepted, HandoffStatus.consumed}:
        return HandoffNotActionableError("handoff_already_accepted")
    if status is HandoffStatus.declined:
        return HandoffNotActionableError("handoff_declined")
    if status is HandoffStatus.failed:
        return HandoffNotActionableError("handoff_failed")
    return HandoffNotActionableError()


def _safe_error_code(error_code: str) -> str:
    if (
        error_code
        and len(error_code) <= MAX_ERROR_CODE_LENGTH
        and re.fullmatch(r"[a-z0-9_]+", error_code) is not None
    ):
        return error_code
    return "handoff_acceptance_failed"


def _token_is_expired(record: HandoffRecord, now: datetime) -> bool:
    return record.expires_at <= now
