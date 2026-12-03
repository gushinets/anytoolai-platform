"""Production composition root for the A11 DB-backed workflow worker.

Alongside apps/platform-api/bootstrap.py and scripts/agent/validate_configs.py, this is one of
the only modules allowed to import a product-platforms package (see
docs/architecture/platform-boundaries.md and tests/architecture's freelancer-suite import-
boundary proof). All three must compose the identical default bundle set (ANY-32 code review
finding: the worker previously never composed any ProductBundle, so it could accept/execute a job
referencing a product workflow that apps/platform-api had validated but the worker's own registry
never loaded)."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from anytoolai_freelancer_suite.bundle import FreelancerSuiteBundle
from anytoolai_platform_actions.structured_llm.cross_validation import (
    build_input_validators,
    build_output_cross_validators,
)
from anytoolai_platform_actions.structured_llm.executor import StructuredLlmActionExecutor
from anytoolai_platform_core.actions.repository import ActionRunRepository
from anytoolai_platform_core.actions.runner import ActionRunner, ActionRunService
from anytoolai_platform_core.artifacts.repository import ArtifactRepository
from anytoolai_platform_core.artifacts.service import ArtifactService
from anytoolai_platform_core.bootstrap.registry import build_config_registry
from anytoolai_platform_core.config.errors import RESERVED_BUNDLE_IDS, check_ids_are_unique
from anytoolai_platform_core.config.registry import ConfigRegistry
from anytoolai_platform_core.events.emitter import EventEmitter
from anytoolai_platform_core.events.repository import EventLogRepository
from anytoolai_platform_core.providers.catalog import (
    default_model_capability_overrides_path,
    load_model_capability_overrides,
)
from anytoolai_platform_core.providers.catalog_refresh import (
    ModelCatalogRefreshService,
    ModelCatalogSource,
)
from anytoolai_platform_core.providers.catalog_settings import ModelCatalogSettings
from anytoolai_platform_core.providers.gateway import (
    ProviderGateway,
    build_default_provider_adapters,
    build_openai_model_catalog_source,
)
from anytoolai_platform_core.providers.policies import ProviderPolicyResolver
from anytoolai_platform_core.providers.repository import (
    DurableProviderCallLedger,
    ProviderCallRepository,
)
from anytoolai_platform_core.storage.db import create_sync_engine
from anytoolai_platform_core.storage.transactions import (
    build_session_factory,
    engine_from_session_factory,
)
from anytoolai_platform_core.workflows.repository import JobRepository
from anytoolai_platform_core.workflows.runner import (
    SequentialWorkflowRunner,
    WorkflowJobService,
)
from anytoolai_platform_sdk import ProductBundle
from sqlalchemy.orm import Session, sessionmaker

from anytoolai_platform_worker.exhaustion import ExhaustionSettings, build_exhaustion_delivery
from anytoolai_platform_worker.handlers.run_workflow import RunWorkflowHandler
from anytoolai_platform_worker.lease import build_job_lease
from anytoolai_platform_worker.queues import DatabaseJobQueue
from anytoolai_platform_worker.reconciliation import build_job_lease_reconciler
from anytoolai_platform_worker.worker import Worker

# Named (not inline) so it can be tested against apps/platform-api/bootstrap.py's identically-
# named DEFAULT_PRODUCT_BUNDLES -- both must resolve to the same bundle set (ANY-32 code review
# finding), or the API can accept a product workflow this worker's own registry never loaded.
DEFAULT_PRODUCT_BUNDLES: tuple[ProductBundle, ...] = (FreelancerSuiteBundle(),)


def build_worker(
    *,
    database_url: str | None = None,
    decode_database_name: bool = False,
    session_factory: sessionmaker[Session] | None = None,
    config_root: Path | None = None,
    config_registry: ConfigRegistry | None = None,
    bundles: Sequence[ProductBundle] | None = None,
    provider_adapters: Mapping[str, Any] | None = None,
    durable_provider_call_ledger: DurableProviderCallLedger | None = None,
    poll_interval_seconds: float = 1.0,
    enabled_product_ids: frozenset[str] | None = None,
    model_catalog_source: ModelCatalogSource | None = None,
    model_catalog_settings: ModelCatalogSettings | None = None,
    exhaustion_settings: ExhaustionSettings | None = None,
) -> Worker:
    """Build the production graph, with explicit test seams for DB and provider adapters.

    decode_database_name is forwarded to create_sync_engine() verbatim -- see its own
    docstring; it must be True only when database_url came from
    anytoolai_platform_core.storage.db.build_postgres_url_from_env().

    `bundles` defaults to DEFAULT_PRODUCT_BUNDLES, identical to
    apps/platform-api/bootstrap.py's `build_runtime` default -- the worker must resolve the same
    product config roots the API validated, or a job the API accepted can fail at execution time
    on a workflow/action lookup the worker's registry never loaded. Ignored when `config_registry`
    is passed explicitly (a test-only seam that fully replaces registry construction).
    """

    if session_factory is None:
        if not database_url:
            raise ValueError("database_url is required when session_factory is not provided")
        session_factory = build_session_factory(
            create_sync_engine(database_url, decode_database_name=decode_database_name)
        )

    if config_registry is None:
        resolved_bundles = list(bundles) if bundles is not None else list(DEFAULT_PRODUCT_BUNDLES)
        check_ids_are_unique(
            (bundle.bundle_id for bundle in resolved_bundles),
            reserved=RESERVED_BUNDLE_IDS,
            ref_type="bundle_id",
            context="composed bundles",
        )
        extra_product_roots = [
            root for bundle in resolved_bundles for root in bundle.config_roots()
        ]
        config_registry = build_config_registry(
            config_root,
            extra_product_roots=extra_product_roots,
            result_projectors={
                workflow_id: projector
                for bundle in resolved_bundles
                for workflow_id, projector in bundle.result_projectors().items()
            },
        )
    registry = config_registry
    adapters = dict(provider_adapters or build_default_provider_adapters(config_root))
    # Resolved eagerly here (not inside runner_factory) so a bad cross_validator_ref/
    # input_validator_ref raises ValidatorRefNotFoundError at worker startup, not on
    # the first job of the affected action_type.
    output_cross_validators = build_output_cross_validators(registry.action_definitions)
    input_validators = build_input_validators(registry.action_definitions)

    engine = engine_from_session_factory(session_factory)
    ledger_engine: sa.Engine | None = None
    if durable_provider_call_ledger is not None:
        durable_ledger: DurableProviderCallLedger | None = durable_provider_call_ledger
    elif engine.dialect.name == "postgresql":
        # Dedicated small pool matching build_job_lease(engine): the workflow transaction
        # holds one connection from `engine` for the whole job, so sharing `engine` would
        # deadlock when the main pool has pool_size=1, max_overflow=0 or is saturated.
        ledger_engine = sa.create_engine(
            engine.url,
            future=True,
            pool_size=2,
            max_overflow=0,
            pool_pre_ping=True,
        )
        durable_ledger = DurableProviderCallLedger(build_session_factory(ledger_engine))
    else:
        durable_ledger = None

    def runner_factory(session: Session) -> SequentialWorkflowRunner:
        event_emitter = EventEmitter(EventLogRepository(session))
        artifact_repository = ArtifactRepository(session)
        artifact_service = ArtifactService(artifact_repository, event_emitter)
        provider_gateway = ProviderGateway(
            adapters,
            policy_resolver=ProviderPolicyResolver(registry),
            provider_call_repository=(
                None if durable_ledger is not None else ProviderCallRepository(session)
            ),
            durable_ledger=durable_ledger,
            event_emitter=event_emitter,
        )
        structured_executor = StructuredLlmActionExecutor(
            config_registry=registry,
            provider_gateway=provider_gateway,
            artifact_service=artifact_service,
            output_cross_validators=output_cross_validators,
        )
        action_runner = ActionRunner(
            session=session,
            config_registry=registry,
            action_run_service=ActionRunService(
                ActionRunRepository(session),
                event_emitter,
            ),
            executors={structured_executor.executor_id: structured_executor},
            artifact_repository=artifact_repository,
            input_validators=input_validators,
        )
        return SequentialWorkflowRunner(
            session=session,
            config_registry=registry,
            job_service=WorkflowJobService(JobRepository(session), event_emitter),
            action_runner=action_runner,
            artifact_service=artifact_service,
            event_emitter=event_emitter,
        )

    lease = build_job_lease(engine)

    handler = RunWorkflowHandler(
        session_factory=session_factory,
        runner_factory=runner_factory,
        lease=lease,
        config_registry=registry,
        enabled_product_ids=enabled_product_ids,
        on_dispose=ledger_engine.dispose if ledger_engine is not None else None,
    )
    reconciler = build_job_lease_reconciler(
        engine,
        session_factory=session_factory,
        lease=lease,
        terminator=handler,
    )
    catalog_settings = model_catalog_settings or ModelCatalogSettings.from_env()
    if model_catalog_source is None:
        api_key = os.getenv("OPENAI_API_KEY", "")
        if api_key.strip():
            model_catalog_source = build_openai_model_catalog_source(
                api_key=api_key,
                timeout_seconds=catalog_settings.fetch_timeout_seconds,
            )
    catalog_refresh_hook = (
        None
        if model_catalog_source is None
        else ModelCatalogRefreshService(
            session_factory=session_factory,
            account_scope=catalog_settings.account_scope,
            source=model_catalog_source,
            overrides=load_model_capability_overrides(
                default_model_capability_overrides_path(config_root)
            ),
            ttl=catalog_settings.ttl,
            retry_after=catalog_settings.refresh_cooldown,
            lease_duration=catalog_settings.lease_duration,
        )
    )
    return Worker(
        handler,
        job_queue=DatabaseJobQueue(session_factory),
        poll_interval_seconds=poll_interval_seconds,
        reconciler=reconciler,
        catalog_refresh_hook=catalog_refresh_hook,
        exhaustion_delivery=build_exhaustion_delivery(engine, delivery_settings)
        if (delivery_settings := exhaustion_settings or ExhaustionSettings.from_env()) is not None
        else None,
    )
