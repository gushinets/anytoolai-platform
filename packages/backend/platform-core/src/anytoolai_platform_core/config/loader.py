"""Deterministic config loader for MVP-A."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from anytoolai_platform_core.actions.models import (
    ActionConfiguration,
    ActionDefinition,
    ActionExecutor,
)
from anytoolai_platform_core.common.literal_source import (
    LITERAL_SOURCE_PREFIX,
    parse_strict_literal_json,
)
from anytoolai_platform_core.config.contextual_review import resolve_contextual_review
from anytoolai_platform_core.config.errors import (
    BrokenReferenceError,
    ConfigError,
    DuplicateConfigIdError,
    InvalidConfigShapeError,
    MissingConfigFileError,
    RegistryLoadError,
)
from anytoolai_platform_core.config.registry import (
    ConfigRegistry,
    PromptDefinition,
    RegionDefinition,
    SchemaDefinition,
    TenantDefinition,
)
from anytoolai_platform_core.events.client_events import CLIENT_EVENT_PROPERTY_TYPES
from anytoolai_platform_core.handoffs.models import (
    HandoffDefinition,
    HandoffStartPolicy,
)
from anytoolai_platform_core.products.models import (
    FrontendDefinition,
    FrontendType,
    ProductDefinition,
    UsageMetricDefinition,
)
from anytoolai_platform_core.providers.models import (
    ProviderPolicy,
    ProviderRetryHardLimits,
    ProviderRetryPolicy,
    ProviderTransportRetryPolicy,
    ProviderValidationRetryPolicy,
    StructuredOutputMode,
)
from anytoolai_platform_core.quotas.models import (
    QuotaDimension,
    QuotaPeriod,
    QuotaPolicy,
    QuotaUnit,
)
from anytoolai_platform_core.scenarios.models import ScenarioDefinition
from anytoolai_platform_core.workflows.errors import WorkflowStepContractValidationError
from anytoolai_platform_core.workflows.mappings import validate_step_contract
from anytoolai_platform_core.workflows.models import (
    WorkflowDefinition,
    WorkflowStepDefinition,
)
from jsonschema import SchemaError
from jsonschema.validators import validator_for

VERSION_SUFFIX_PATTERN = re.compile(r"(?P<separator>[._])v(?P<version>\d+)$")
PROMPT_FRONT_MATTER_PATTERN = re.compile(
    r"\A---\r?\n(?P<front_matter>.*?)\r?\n---\r?\n(?P<body>.*)\Z",
    re.DOTALL,
)

FORBIDDEN_RAW_LLM_FIELDS = frozenset(
    {
        "api_base",
        "base_url",
        "fallback_policy",
        "gateway_backend",
        "gateway_model",
        "max_retries",
        "max_tokens",
        "model",
        "model_ref",
        "num_retries",
        "presence_penalty",
        "provider",
        "reasoning_effort",
        "response_format",
        "response_schema",
        "retry_policy",
        "seed",
        "stop",
        "stream",
        "structured_output",
        "structured_output_mode",
        "temperature",
        "timeout_seconds",
        "tool_choice",
        "tools",
        "top_p",
    }
)
FORBIDDEN_RAW_LLM_PREFIXES = ("litellm_",)
LEGACY_PROVIDER_POLICY_RETRY_FIELDS = frozenset(
    {
        "litellm_num_retries_per_attempt",
        "max_physical_provider_calls_per_action",
        "max_retries",
        "transport_max_attempts",
        "transport_owner",
        "validation_max_attempts",
        "validation_owner",
    }
)
PROVIDER_RETRY_POLICY_FIELDS = frozenset({"transport", "validation", "hard_limits"})
PROVIDER_TRANSPORT_RETRY_POLICY_FIELDS = frozenset(
    {"owner", "max_attempts", "litellm_num_retries_per_attempt"}
)
PROVIDER_VALIDATION_RETRY_POLICY_FIELDS = frozenset({"owner", "max_attempts"})
PROVIDER_RETRY_HARD_LIMIT_FIELDS = frozenset({"max_physical_provider_calls_per_action"})


def load_yaml_file(path: Path) -> dict[str, Any]:
    """Load and parse a YAML file."""
    if not path.exists():
        raise MissingConfigFileError(path)

    loader_class = _build_unique_key_yaml_loader(path)
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = yaml.load(handle, Loader=loader_class) or {}  # noqa: S506 - loader_class is a SafeLoader subclass
    except yaml.YAMLError as exc:
        raise InvalidConfigShapeError(
            path,
            "YAML parsing failed",
        ) from exc

    if not isinstance(data, dict):
        raise InvalidConfigShapeError(
            path,
            "Expected a YAML mapping at root level",
        )
    return data


def load_json_file(path: Path) -> dict[str, Any]:
    """Load and parse a JSON file."""
    if not path.exists():
        raise MissingConfigFileError(path)

    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)

    if not isinstance(data, dict):
        raise InvalidConfigShapeError(
            path,
            "Expected a JSON object at root level",
        )
    return data


def parse_enum_value(
    enum_type: type[Any],
    raw_value: Any,
    *,
    field_name: str,
    file_path: Path,
    config_id: str | None = None,
    ref_type: str | None = None,
) -> Any:
    """Parse an enum value and raise a structured config error on failure."""
    try:
        return enum_type(raw_value)
    except ValueError as exc:
        allowed_values = ", ".join(member.value for member in enum_type)
        raise InvalidConfigShapeError(
            file_path,
            (f"Invalid {field_name} value {raw_value!r}; expected one of: {allowed_values}"),
            config_id=config_id,
            ref_type=ref_type or field_name,
            ref_value=str(raw_value),
        ) from exc


def _stringify_config_value(value: Any) -> str:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return str(value)
    try:
        return json.dumps(value, sort_keys=True)
    except TypeError:
        return repr(value)


def _is_forbidden_raw_llm_field(field_name: str) -> bool:
    if field_name in FORBIDDEN_RAW_LLM_FIELDS:
        return True
    return any(field_name.startswith(prefix) for prefix in FORBIDDEN_RAW_LLM_PREFIXES)


def _find_forbidden_raw_llm_field(
    payload: Any,
    *,
    current_path: str = "",
    recursive: bool = False,
) -> tuple[str, Any] | None:
    if isinstance(payload, dict):
        for field_name, value in payload.items():
            field_path = f"{current_path}.{field_name}" if current_path else field_name
            if _is_forbidden_raw_llm_field(field_name):
                return field_path, value
            if recursive:
                found = _find_forbidden_raw_llm_field(
                    value,
                    current_path=field_path,
                    recursive=True,
                )
                if found is not None:
                    return found
        return None

    if recursive and isinstance(payload, list):
        for index, item in enumerate(payload):
            item_path = f"{current_path}[{index}]"
            found = _find_forbidden_raw_llm_field(
                item,
                current_path=item_path,
                recursive=True,
            )
            if found is not None:
                return found
        return None

    return None


def _split_prompt_front_matter(path: Path, content: str) -> tuple[dict[str, Any], str]:
    match = PROMPT_FRONT_MATTER_PATTERN.match(content)
    if match is None:
        if content.startswith("---"):
            raise InvalidConfigShapeError(
                path,
                "Prompt front matter started with '---' but closing '---' was not found",
            )
        return {}, content

    try:
        front_matter = (
            yaml.load(
                match.group("front_matter"),
                Loader=_build_unique_key_yaml_loader(path),
            )
            or {}
        )
    except yaml.YAMLError as exc:
        raise InvalidConfigShapeError(
            path,
            "Prompt front matter contains invalid YAML",
        ) from exc
    if not isinstance(front_matter, dict):
        raise InvalidConfigShapeError(
            path,
            "Prompt front matter must be a YAML mapping",
        )

    return front_matter, match.group("body")


def _parse_positive_int_field(
    raw_value: Any,
    *,
    field_name: str,
    file_path: Path,
    config_id: str,
    ref_type: str,
) -> int:
    if not isinstance(raw_value, int) or isinstance(raw_value, bool) or raw_value < 1:
        raise InvalidConfigShapeError(
            file_path,
            f"{field_name} must be an integer greater than or equal to 1",
            config_id=config_id,
            ref_type=ref_type,
            ref_value=_stringify_config_value(raw_value),
        )
    return raw_value


def _parse_optional_bool_field(
    raw_value: Any,
    *,
    field_name: str,
    file_path: Path,
    config_id: str,
) -> bool:
    if raw_value is None:
        return False
    if not isinstance(raw_value, bool):
        raise InvalidConfigShapeError(
            file_path,
            f"{field_name} must be a boolean if set",
            config_id=config_id,
            ref_type=field_name,
            ref_value=_stringify_config_value(raw_value),
        )
    return raw_value


def _parse_required_bool_field(
    raw_value: Any,
    *,
    field_name: str,
    file_path: Path,
    config_id: str,
) -> bool:
    if not isinstance(raw_value, bool):
        raise InvalidConfigShapeError(
            file_path,
            f"{field_name} must be a boolean",
            config_id=config_id,
            ref_type=field_name,
            ref_value=_stringify_config_value(raw_value),
        )
    return raw_value


def _parse_nonblank_string_field(
    raw_value: Any,
    *,
    field_name: str,
    file_path: Path,
    config_id: str,
) -> str:
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise InvalidConfigShapeError(
            file_path,
            f"{field_name} must be a nonblank string",
            config_id=config_id,
            ref_type=field_name,
            ref_value=_stringify_config_value(raw_value),
        )
    return raw_value


def _reject_unexpected_mapping_keys(
    mapping: dict[str, Any],
    *,
    allowed_keys: set[str],
    field_name: str,
    file_path: Path,
    config_id: str,
) -> None:
    unexpected_keys = sorted(set(mapping) - allowed_keys)
    if not unexpected_keys:
        return

    unexpected_key = unexpected_keys[0]
    raise InvalidConfigShapeError(
        file_path,
        f"{field_name} contains unsupported field '{unexpected_key}'",
        config_id=config_id,
        ref_type=unexpected_key,
        ref_value=_stringify_config_value(mapping[unexpected_key]),
    )


def _build_unique_key_yaml_loader(
    file_path: Path,
) -> type[yaml.SafeLoader]:
    class _UniqueKeySafeLoader(yaml.SafeLoader):
        pass

    def _construct_mapping(
        loader: yaml.SafeLoader,
        node: yaml.nodes.MappingNode,
        deep: bool = False,
    ) -> dict[str, Any]:
        mapping: dict[str, Any] = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if key in mapping:
                raise InvalidConfigShapeError(
                    file_path,
                    f"Duplicate YAML key '{key}' is not allowed",
                    ref_type="duplicate_key",
                    ref_value=_stringify_config_value(key),
                )
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    _UniqueKeySafeLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
        _construct_mapping,
    )
    return _UniqueKeySafeLoader


def _validate_handoff_literal_source(
    source: str,
    *,
    field_name: str,
    path: Path,
    config_id: str | None,
    ref_type: str,
    ref_value: str,
) -> None:
    payload = source[len(LITERAL_SOURCE_PREFIX) :]
    try:
        parse_strict_literal_json(payload)
    except json.JSONDecodeError as exc:
        raise InvalidConfigShapeError(
            path,
            f"Handoff {field_name} literal source is not valid JSON: {source}",
            config_id=config_id,
            ref_type=ref_type,
            ref_value=ref_value,
        ) from exc


def _handoff_mapping(
    value: Any,
    *,
    field_name: str,
    path: Path,
    config_id: str | None,
    ref_type: str,
    ref_value: str,
    allow_literal: bool,
) -> dict[str, str]:
    if not isinstance(value, dict):
        raise InvalidConfigShapeError(
            path,
            f"Handoff {field_name} must be a mapping",
            config_id=config_id,
            ref_type=ref_type,
            ref_value=ref_value,
        )
    normalized: dict[str, str] = {}
    for target, source in value.items():
        if not isinstance(target, str) or not target.strip():
            raise InvalidConfigShapeError(
                path,
                f"Handoff {field_name} targets must be non-empty strings",
                config_id=config_id,
                ref_type=ref_type,
                ref_value=ref_value,
            )
        if (
            any(marker in target for marker in ("[", "]", ".."))
            or target.startswith(".")
            or target.endswith(".")
        ):
            raise InvalidConfigShapeError(
                path,
                f"Handoff {field_name} target path is unsupported: {target}",
                config_id=config_id,
                ref_type=ref_type,
                ref_value=ref_value,
            )
        if not isinstance(source, str) or not source.strip():
            raise InvalidConfigShapeError(
                path,
                f"Handoff {field_name} sources must be non-empty strings",
                config_id=config_id,
                ref_type=ref_type,
                ref_value=ref_value,
            )
        is_literal_source = source.startswith(LITERAL_SOURCE_PREFIX)
        if is_literal_source and not allow_literal:
            raise InvalidConfigShapeError(
                path,
                f"Handoff {field_name} does not allow literal: sources; "
                f"only artifact.content_json paths are permitted here: {source}",
                config_id=config_id,
                ref_type=ref_type,
                ref_value=ref_value,
            )
        if is_literal_source:
            _validate_handoff_literal_source(
                source,
                field_name=field_name,
                path=path,
                config_id=config_id,
                ref_type=ref_type,
                ref_value=ref_value,
            )
        elif (
            (source != "artifact.content_json" and not source.startswith("artifact.content_json."))
            or any(marker in source for marker in ("[", "]", ".."))
            or source.endswith(".")
        ):
            raise InvalidConfigShapeError(
                path,
                f"Handoff {field_name} source must use artifact.content_json paths: {source}",
                config_id=config_id,
                ref_type=ref_type,
                ref_value=ref_value,
            )
        normalized[target] = source
    conflict = _find_handoff_mapping_target_conflict(normalized)
    if conflict is not None:
        parent_path, nested_path = conflict
        raise InvalidConfigShapeError(
            path,
            (
                f"Handoff {field_name} target paths conflict: "
                f"{parent_path} is a prefix of {nested_path}"
            ),
            config_id=config_id,
            ref_type=ref_type,
            ref_value=f"{parent_path} <> {nested_path}",
        )
    return normalized


def _find_handoff_mapping_target_conflict(
    mapping: dict[str, str],
) -> tuple[str, str] | None:
    parsed_paths = sorted((tuple(path.split(".")), path) for path in mapping)
    for index, (parent_parts, parent_path) in enumerate(parsed_paths):
        for nested_parts, nested_path in parsed_paths[index + 1 :]:
            if len(parent_parts) < len(nested_parts) and (
                nested_parts[: len(parent_parts)] == parent_parts
            ):
                return parent_path, nested_path
    return None


# The categorical (string-valued) ANY-17 client-event properties a product's analytics.yaml may
# declare a closed vocabulary for -- field_count is int-typed and has no vocabulary concept, so
# it's deliberately excluded. Restricting to this set at load time means a typo like "mod" or
# "gap_categry" fails validate-configs immediately, instead of silently declaring a vocabulary
# entry ClientEventService never consults (it only ever looks up "mode"/"gap_category" by exact
# name), which would otherwise leave the real key's vocabulary empty with no diagnostic.
CLIENT_EVENT_CATEGORICAL_PROPERTY_KEYS = frozenset(
    key for key, value_type in CLIENT_EVENT_PROPERTY_TYPES.items() if value_type is str
)


class ConfigLoader:
    """Build an immutable ``ConfigRegistry`` from the repo config tree."""

    def __init__(
        self,
        config_root: Path,
        *,
        extra_product_roots: Sequence[Path] = (),
    ) -> None:
        self.config_root = config_root
        # Fully-formed product directories contributed by the application composition root (e.g.
        # a ProductBundle's config_roots()), loaded alongside config_root's own "products"
        # subdirectory -- see _load_products. Deliberately Path-only and ProductBundle-ignorant:
        # platform-core must never import a product bundle package (see
        # docs/architecture/platform-boundaries.md).
        self.extra_product_roots = tuple(extra_product_roots)
        self.tenants: dict[str, TenantDefinition] = {}
        self.regions: dict[str, RegionDefinition] = {}
        self.provider_policies: dict[str, ProviderPolicy] = {}
        self.action_definitions: dict[str, ActionDefinition] = {}
        self.action_configurations: dict[str, ActionConfiguration] = {}
        self.workflows: dict[str, WorkflowDefinition] = {}
        self.scenarios: dict[str, ScenarioDefinition] = {}
        self.products: dict[str, ProductDefinition] = {}
        self.prompts: dict[str, PromptDefinition] = {}
        self.schemas: dict[str, SchemaDefinition] = {}
        self.quotas: dict[str, QuotaPolicy] = {}
        self.handoffs: dict[str, HandoffDefinition] = {}
        self.errors: list[ConfigError] = []
        self.product_dirs: dict[str, Path] = {}
        self.source_paths: dict[tuple[str, str], Path] = {}

    def load(self) -> ConfigRegistry:
        """Load the config tree and return an immutable registry."""
        try:
            self._load_tenants()
            self._load_regions()
            self._load_provider_policies()
            self._load_action_definitions()
            self._load_products()
            self._load_prompts()
            self._load_schemas()
            self._validate_cross_references()

            if self.errors:
                raise RegistryLoadError(
                    f"Config registry load failed with {len(self.errors)} error(s)",
                    errors=self.errors,
                )

            return ConfigRegistry(
                loaded_from=self.config_root.resolve(),
                tenants=dict(self.tenants),
                regions=dict(self.regions),
                provider_policies=dict(self.provider_policies),
                action_definitions=dict(self.action_definitions),
                action_configurations=dict(self.action_configurations),
                workflows=dict(self.workflows),
                scenarios=dict(self.scenarios),
                products=dict(self.products),
                prompts=dict(self.prompts),
                schemas=dict(self.schemas),
                quotas=dict(self.quotas),
                handoffs=dict(self.handoffs),
            )
        except RegistryLoadError as error:
            if not error.errors:
                preserved_errors = self._preserved_config_errors_from_exception(error)
                if preserved_errors:
                    raise RegistryLoadError(
                        error.message,
                        errors=preserved_errors,
                    ) from error
            raise
        except ConfigError as error:
            raise RegistryLoadError(
                "Config registry load failed with 1 error(s)",
                errors=[error],
            ) from error
        except Exception as exc:  # pragma: no cover - defensive wrapper
            preserved_errors = self._preserved_config_errors_from_exception(exc)
            raise RegistryLoadError(
                "Unexpected error during config load",
                context=str(exc),
                errors=preserved_errors,
            ) from exc

    def _remember_source(self, config_type: str, config_id: str, file_path: Path) -> None:
        self.source_paths[(config_type, config_id)] = file_path

    def _source_for(
        self,
        config_type: str,
        config_id: str,
        fallback: Path,
    ) -> Path:
        return self.source_paths.get((config_type, config_id), fallback)

    def _append_error(self, error: ConfigError) -> None:
        self.errors.append(error)

    def _check_duplicate(
        self,
        *,
        id_type: str,
        id_value: str,
        registry: Mapping[str, Any],
        source_kind: str,
        path: Path,
    ) -> None:
        if id_value not in registry:
            return
        raise DuplicateConfigIdError(
            id_type, id_value, self._source_for(source_kind, id_value, path), path
        )

    def _require_fields(
        self,
        data: dict[str, Any],
        *,
        required: Sequence[str],
        not_none_fields: Sequence[str] = (),
        noun: str,
        path: Path,
        config_id: str | None = None,
    ) -> None:
        """Raises one InvalidConfigShapeError listing every missing field, not one error per
        field -- callers get the full set of gaps in a single pass instead of fixing and
        re-running once per field."""
        missing = [
            name
            for name in required
            if not (
                data.get(name) is not None if name in not_none_fields else bool(data.get(name))
            )
        ]
        if missing:
            raise InvalidConfigShapeError(
                path,
                f"{noun} missing required fields: {', '.join(missing)}",
                config_id=config_id,
            )

    def _preserved_config_errors_from_exception(
        self,
        exc: BaseException,
    ) -> list[ConfigError]:
        preserved_errors: list[ConfigError] = []
        seen: set[int] = set()

        def add_error(error: ConfigError) -> None:
            if id(error) in seen:
                return
            preserved_errors.append(error)
            seen.add(id(error))

        for error in self.errors:
            add_error(error)

        for candidate in (exc.__cause__, exc.__context__):
            if isinstance(candidate, RegistryLoadError):
                for nested_error in candidate.errors:
                    add_error(nested_error)
            elif isinstance(candidate, ConfigError):
                add_error(candidate)

        return preserved_errors

    def _missing_required_file_error(
        self,
        path: Path,
        *,
        config_id: str,
        ref_type: str,
        reason: str,
        ref_value: str | None = None,
    ) -> MissingConfigFileError:
        return MissingConfigFileError(
            path,
            reason,
            config_id=config_id,
            ref_type=ref_type,
            ref_value=ref_value or path.name,
        )

    def _require_file(
        self,
        path: Path,
        *,
        config_id: str,
        ref_type: str,
        reason: str,
        ref_value: str | None = None,
    ) -> Path:
        if path.exists():
            return path
        raise self._missing_required_file_error(
            path,
            reason=reason,
            config_id=config_id,
            ref_type=ref_type,
            ref_value=ref_value or path.name,
        )

    def _require_mapping_file(
        self,
        path: Path,
        *,
        config_id: str,
        ref_type: str,
        reason: str,
        ref_value: str | None = None,
    ) -> dict[str, Any]:
        self._require_file(
            path,
            config_id=config_id,
            ref_type=ref_type,
            reason=reason,
            ref_value=ref_value or path.name,
        )
        try:
            return load_yaml_file(path)
        except MissingConfigFileError as exc:
            raise self._missing_required_file_error(
                exc.file_path or path,
                reason=reason,
                config_id=config_id,
                ref_type=ref_type,
                ref_value=ref_value or path.name,
            ) from exc

    def _require_json_file(
        self,
        path: Path,
        *,
        config_id: str,
        ref_type: str,
        reason: str,
        ref_value: str | None = None,
    ) -> dict[str, Any]:
        self._require_file(
            path,
            config_id=config_id,
            ref_type=ref_type,
            reason=reason,
            ref_value=ref_value or path.name,
        )
        try:
            return load_json_file(path)
        except MissingConfigFileError as exc:
            raise self._missing_required_file_error(
                exc.file_path or path,
                reason=reason,
                config_id=config_id,
                ref_type=ref_type,
                ref_value=ref_value or path.name,
            ) from exc

    def _require_product_mapping_file(
        self,
        path: Path,
        *,
        product_id: str,
        ref_type: str,
        reason: str,
    ) -> dict[str, Any]:
        return self._require_mapping_file(
            path,
            config_id=product_id,
            ref_type=ref_type,
            ref_value=path.name,
            reason=reason,
        )

    def _require_mapping_entry(
        self,
        entry: Any,
        *,
        file_path: Path,
        config_id: str,
        entry_type: str,
        ref_type: str,
    ) -> dict[str, Any]:
        if isinstance(entry, dict):
            return entry
        raise InvalidConfigShapeError(
            file_path,
            f"Expected each {entry_type} entry to be a mapping, got: {entry!r}",
            config_id=config_id,
            ref_type=ref_type,
            ref_value=type(entry).__name__,
        )

    def _require_string_list_field(
        self,
        value: Any,
        *,
        file_path: Path,
        config_id: str,
        field_name: str,
    ) -> list[str]:
        if not isinstance(value, list):
            raise InvalidConfigShapeError(
                file_path,
                f"{field_name} must be a list of strings",
                config_id=config_id,
                ref_type=field_name,
                ref_value=type(value).__name__,
            )

        for item in value:
            if isinstance(item, str):
                continue
            raise InvalidConfigShapeError(
                file_path,
                f"{field_name} must contain only strings",
                config_id=config_id,
                ref_type=field_name,
                ref_value=_stringify_config_value(item),
            )

        return value

    def _reject_forbidden_raw_llm_fields(
        self,
        *,
        payload: Any,
        file_path: Path,
        config_kind: str,
        config_id: str | None = None,
        recursive: bool = False,
    ) -> None:
        found = _find_forbidden_raw_llm_field(payload, recursive=recursive)
        if found is None:
            return

        field_path, field_value = found
        raise InvalidConfigShapeError(
            file_path,
            (
                f"{config_kind} configs must not define raw provider/model/LiteLLM "
                f"field '{field_path}'; keep provider/model routing and request "
                "settings in provider policy/model registry files and use "
                "`provider_policy_ref` instead"
            ),
            config_id=config_id,
            ref_type=field_path,
            ref_value=_stringify_config_value(field_value),
        )

    def _parse_provider_retry_policy(
        self,
        *,
        policy_data: dict[str, Any],
        file_path: Path,
        policy_id: str,
    ) -> ProviderRetryPolicy:
        retry_policy = policy_data.get("retry_policy")
        if not isinstance(retry_policy, dict):
            raise InvalidConfigShapeError(
                file_path,
                "Provider policy must define retry_policy as a mapping",
                config_id=policy_id,
                ref_type="retry_policy",
                ref_value=_stringify_config_value(retry_policy),
            )

        for legacy_field in LEGACY_PROVIDER_POLICY_RETRY_FIELDS:
            if legacy_field in policy_data:
                raise InvalidConfigShapeError(
                    file_path,
                    (
                        f"Provider policy uses legacy retry field '{legacy_field}'; "
                        "use the ADR 0007 split retry_policy contract"
                    ),
                    config_id=policy_id,
                    ref_type=legacy_field,
                    ref_value=_stringify_config_value(policy_data.get(legacy_field)),
                )
            if legacy_field in retry_policy:
                raise InvalidConfigShapeError(
                    file_path,
                    (
                        f"Provider policy uses legacy retry field "
                        f"'retry_policy.{legacy_field}'; use transport, validation, "
                        "and hard_limits sections instead"
                    ),
                    config_id=policy_id,
                    ref_type=legacy_field,
                    ref_value=_stringify_config_value(retry_policy.get(legacy_field)),
                )

        _reject_unexpected_mapping_keys(
            retry_policy,
            allowed_keys=PROVIDER_RETRY_POLICY_FIELDS,
            field_name="Provider policy retry_policy",
            file_path=file_path,
            config_id=policy_id,
        )

        transport = retry_policy.get("transport")
        if not isinstance(transport, dict):
            raise InvalidConfigShapeError(
                file_path,
                "Provider policy retry_policy.transport must be a mapping",
                config_id=policy_id,
                ref_type="transport",
                ref_value=_stringify_config_value(transport),
            )

        _reject_unexpected_mapping_keys(
            transport,
            allowed_keys=PROVIDER_TRANSPORT_RETRY_POLICY_FIELDS,
            field_name="Provider policy retry_policy.transport",
            file_path=file_path,
            config_id=policy_id,
        )

        validation = retry_policy.get("validation")
        if not isinstance(validation, dict):
            raise InvalidConfigShapeError(
                file_path,
                "Provider policy retry_policy.validation must be a mapping",
                config_id=policy_id,
                ref_type="validation",
                ref_value=_stringify_config_value(validation),
            )

        _reject_unexpected_mapping_keys(
            validation,
            allowed_keys=PROVIDER_VALIDATION_RETRY_POLICY_FIELDS,
            field_name="Provider policy retry_policy.validation",
            file_path=file_path,
            config_id=policy_id,
        )

        hard_limits = retry_policy.get("hard_limits")
        if not isinstance(hard_limits, dict):
            raise InvalidConfigShapeError(
                file_path,
                "Provider policy retry_policy.hard_limits must be a mapping",
                config_id=policy_id,
                ref_type="hard_limits",
                ref_value=_stringify_config_value(hard_limits),
            )

        _reject_unexpected_mapping_keys(
            hard_limits,
            allowed_keys=PROVIDER_RETRY_HARD_LIMIT_FIELDS,
            field_name="Provider policy retry_policy.hard_limits",
            file_path=file_path,
            config_id=policy_id,
        )

        transport_owner = transport.get("owner")
        if transport_owner is None:
            raise InvalidConfigShapeError(
                file_path,
                "Provider policy retry_policy.transport.owner is required",
                config_id=policy_id,
                ref_type="owner",
                ref_value=_stringify_config_value(transport_owner),
            )

        transport_attempts_raw = transport.get("max_attempts")
        if transport_attempts_raw is None:
            raise InvalidConfigShapeError(
                file_path,
                "Provider policy retry_policy.transport.max_attempts is required",
                config_id=policy_id,
                ref_type="max_attempts",
                ref_value=_stringify_config_value(transport_attempts_raw),
            )
        transport_attempts = _parse_positive_int_field(
            transport_attempts_raw,
            field_name="retry_policy.transport.max_attempts",
            file_path=file_path,
            config_id=policy_id,
            ref_type="max_attempts",
        )

        litellm_num_retries = transport.get("litellm_num_retries_per_attempt")
        if litellm_num_retries is None:
            raise InvalidConfigShapeError(
                file_path,
                (
                    "Provider policy "
                    "retry_policy.transport.litellm_num_retries_per_attempt is required"
                ),
                config_id=policy_id,
                ref_type="litellm_num_retries_per_attempt",
            )
        if not isinstance(litellm_num_retries, int) or isinstance(
            litellm_num_retries,
            bool,
        ):
            raise InvalidConfigShapeError(
                file_path,
                ("retry_policy.transport.litellm_num_retries_per_attempt must be an integer"),
                config_id=policy_id,
                ref_type="litellm_num_retries_per_attempt",
                ref_value=_stringify_config_value(litellm_num_retries),
            )
        if litellm_num_retries != 0:
            raise InvalidConfigShapeError(
                file_path,
                ("MVP-A requires retry_policy.transport.litellm_num_retries_per_attempt to be 0"),
                config_id=policy_id,
                ref_type="litellm_num_retries_per_attempt",
                ref_value=_stringify_config_value(litellm_num_retries),
            )

        validation_owner = validation.get("owner")
        if validation_owner is None:
            raise InvalidConfigShapeError(
                file_path,
                "Provider policy retry_policy.validation.owner is required",
                config_id=policy_id,
                ref_type="owner",
                ref_value=_stringify_config_value(validation_owner),
            )

        validation_attempts_raw = validation.get("max_attempts")
        if validation_attempts_raw is None:
            raise InvalidConfigShapeError(
                file_path,
                "Provider policy retry_policy.validation.max_attempts is required",
                config_id=policy_id,
                ref_type="max_attempts",
                ref_value=_stringify_config_value(validation_attempts_raw),
            )
        validation_attempts = _parse_positive_int_field(
            validation_attempts_raw,
            field_name="retry_policy.validation.max_attempts",
            file_path=file_path,
            config_id=policy_id,
            ref_type="max_attempts",
        )

        max_physical_provider_calls_raw = hard_limits.get("max_physical_provider_calls_per_action")
        if max_physical_provider_calls_raw is None:
            raise InvalidConfigShapeError(
                file_path,
                (
                    "Provider policy "
                    "retry_policy.hard_limits.max_physical_provider_calls_per_action "
                    "is required"
                ),
                config_id=policy_id,
                ref_type="max_physical_provider_calls_per_action",
                ref_value=_stringify_config_value(max_physical_provider_calls_raw),
            )
        max_physical_provider_calls = _parse_positive_int_field(
            max_physical_provider_calls_raw,
            field_name="retry_policy.hard_limits.max_physical_provider_calls_per_action",
            file_path=file_path,
            config_id=policy_id,
            ref_type="max_physical_provider_calls_per_action",
        )

        return ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(
                owner=str(transport_owner),
                max_attempts=transport_attempts,
                litellm_num_retries_per_attempt=litellm_num_retries,
            ),
            validation=ProviderValidationRetryPolicy(
                owner=str(validation_owner),
                max_attempts=validation_attempts,
            ),
            hard_limits=ProviderRetryHardLimits(
                max_physical_provider_calls_per_action=max_physical_provider_calls,
            ),
        )

    def _load_tenants(self) -> None:
        path = self.config_root / "default_tenant.yaml"
        try:
            data = self._require_mapping_file(
                path,
                config_id="kernel",
                ref_type="default_tenant_file",
                ref_value=path.name,
                reason="default_tenant.yaml is required because it owns the default tenant definition",
            )
            tenant_id = data.get("tenant_id")
            display_name = data.get("display_name")

            if not tenant_id or not display_name:
                raise InvalidConfigShapeError(
                    path,
                    "Missing required fields: tenant_id, display_name",
                )

            self.tenants[tenant_id] = TenantDefinition(
                tenant_id=tenant_id,
                display_name=display_name,
                metadata={"_file_path": str(path)},
            )
            self._remember_source("tenant", tenant_id, path)
        except ConfigError as error:
            self._append_error(error)

    def _load_regions(self) -> None:
        path = self.config_root / "regions.yaml"
        try:
            data = self._require_mapping_file(
                path,
                config_id="kernel",
                ref_type="regions_file",
                ref_value=path.name,
                reason="regions.yaml is required because it owns region definitions",
            )
            for region_data in data.get("regions", []):
                region = region_data.get("region")
                display_name = region_data.get("display_name")

                self._require_fields(
                    region_data,
                    required=["region", "display_name"],
                    noun="Region entry",
                    path=path,
                )

                self._check_duplicate(
                    id_type="region",
                    id_value=region,
                    registry=self.regions,
                    source_kind="region",
                    path=path,
                )

                self.regions[region] = RegionDefinition(
                    region=region,
                    display_name=display_name,
                    metadata={"_file_path": str(path)},
                )
                self._remember_source("region", region, path)
        except ConfigError as error:
            self._append_error(error)

    def _load_provider_policies(self) -> None:
        path = self.config_root / "provider_policies.yaml"
        try:
            data = self._require_mapping_file(
                path,
                config_id="kernel",
                ref_type="provider_policies_file",
                ref_value=path.name,
                reason="provider_policies.yaml is required because it owns provider policy definitions",
            )
            for policy_data in data.get("provider_policies", []):
                policy_data = self._require_mapping_entry(
                    policy_data,
                    file_path=path,
                    config_id="kernel",
                    entry_type="provider policy",
                    ref_type="provider_policies_entry",
                )
                policy_id = policy_data.get("provider_policy_ref")
                provider = policy_data.get("provider")
                model = policy_data.get("model")
                required_fields = (
                    "provider_policy_ref",
                    "provider",
                    "model",
                    "temperature",
                    "timeout_seconds",
                    "structured_output_mode",
                )
                missing_fields = [
                    field_name
                    for field_name in required_fields
                    if field_name not in policy_data or policy_data[field_name] is None
                ]

                if not all([policy_id, provider, model]) or missing_fields:
                    raise InvalidConfigShapeError(
                        path,
                        (
                            "Provider policy missing required fields: "
                            f"{', '.join(missing_fields) or policy_data}"
                        ),
                        config_id=policy_id,
                        ref_type=missing_fields[0] if missing_fields else None,
                        ref_value="<missing>" if missing_fields else None,
                    )

                self._check_duplicate(
                    id_type="provider_policy_ref",
                    id_value=policy_id,
                    registry=self.provider_policies,
                    source_kind="provider_policy",
                    path=path,
                )

                metadata = policy_data.get("metadata", {})
                if not isinstance(metadata, dict):
                    raise InvalidConfigShapeError(
                        path,
                        "Provider policy metadata must be a dictionary object",
                        config_id=policy_id,
                        ref_type="metadata",
                        ref_value=str(metadata),
                    )

                if "max_retries" in policy_data:
                    raise InvalidConfigShapeError(
                        path,
                        "Provider policy must use nested retry_policy; legacy max_retries is not allowed",
                        config_id=policy_id,
                        ref_type="max_retries",
                        ref_value=str(policy_data["max_retries"]),
                    )

                self.provider_policies[policy_id] = ProviderPolicy(
                    provider_policy_ref=policy_id,
                    provider=provider,
                    model=model,
                    temperature=policy_data.get("temperature", 0.3),
                    timeout_seconds=policy_data.get("timeout_seconds", 60),
                    retry_policy=self._parse_provider_retry_policy(
                        policy_data=policy_data,
                        file_path=path,
                        policy_id=policy_id,
                    ),
                    fallback_policy=policy_data.get("fallback_policy"),
                    structured_output_mode=parse_enum_value(
                        StructuredOutputMode,
                        policy_data["structured_output_mode"],
                        field_name="structured_output_mode",
                        file_path=path,
                        config_id=policy_id,
                    ),
                    metadata={
                        **metadata,
                        "_file_path": str(path),
                    },
                )
                self._remember_source("provider_policy", policy_id, path)
        except ConfigError as error:
            self._append_error(error)

    def _load_action_definitions(self) -> None:
        action_dir = self.config_root / "action_definitions"
        if not action_dir.exists():
            self._append_error(
                self._missing_required_file_error(
                    action_dir,
                    config_id="kernel",
                    ref_type="action_definitions_dir",
                    ref_value=action_dir.name,
                    reason="action_definitions directory is required because it owns action definitions",
                )
            )
            return

        for path in sorted(action_dir.glob("*.yaml")):
            try:
                data = load_yaml_file(path)
                action_type = data.get("action_type")
                version = data.get("version")
                executor = data.get("executor")
                input_schema_ref = data.get("input_schema_ref")
                output_schema_ref = data.get("output_schema_ref")
                cross_validator_ref = data.get("cross_validator_ref")
                input_validator_ref = data.get("input_validator_ref")

                for ref_field, ref_value in (
                    ("cross_validator_ref", cross_validator_ref),
                    ("input_validator_ref", input_validator_ref),
                ):
                    if ref_field in data and ref_value is None:
                        raise InvalidConfigShapeError(
                            path,
                            f"{ref_field} is null. Atoms with no validator must set "
                            f'{ref_field}: "none" explicitly, not null.',
                            config_id=action_type,
                            ref_type=ref_field,
                            ref_value="null",
                        )
                    if ref_value is not None and (
                        not isinstance(ref_value, str) or not ref_value.strip()
                    ):
                        raise InvalidConfigShapeError(
                            path,
                            f"{ref_field} must be a non-empty string, got {ref_value!r}.",
                            config_id=action_type,
                            ref_type=ref_field,
                            ref_value=_stringify_config_value(ref_value),
                        )

                self._require_fields(
                    data,
                    required=[
                        "action_type",
                        "version",
                        "executor",
                        "input_schema_ref",
                        "output_schema_ref",
                        "cross_validator_ref",
                        "input_validator_ref",
                    ],
                    not_none_fields=["version"],
                    noun="Action definition",
                    path=path,
                    config_id=action_type,
                )

                self._check_duplicate(
                    id_type="action_type",
                    id_value=action_type,
                    registry=self.action_definitions,
                    source_kind="action_definition",
                    path=path,
                )

                self._reject_forbidden_raw_llm_fields(
                    payload=data,
                    file_path=path,
                    config_kind="Action definition",
                    config_id=action_type,
                    recursive=True,
                )

                self.action_definitions[action_type] = ActionDefinition(
                    action_type=action_type,
                    version=version,
                    input_schema_ref=input_schema_ref,
                    output_schema_ref=output_schema_ref,
                    executor=parse_enum_value(
                        ActionExecutor,
                        executor,
                        field_name="executor",
                        file_path=path,
                        config_id=action_type,
                    ),
                    cross_validator_ref=cross_validator_ref,
                    input_validator_ref=input_validator_ref,
                    emits_events=data.get("emits_events", []),
                    description=data.get("description"),
                    metadata={"_file_path": str(path)},
                )
                self._remember_source("action_definition", action_type, path)
            except ConfigError as error:
                self._append_error(error)

    def _load_products(self) -> None:
        products_dir = self.config_root / "products"
        if not products_dir.exists():
            # The kernel's own products/ directory is a hard prerequisite: report it cleanly and
            # stop, rather than also attempting to load bundle-contributed extra_product_roots.
            # Falling through here would mix unrelated bundle errors (or a false-positive
            # success) into RegistryLoadError.errors alongside the real root cause.
            self._append_error(
                self._missing_required_file_error(
                    products_dir,
                    config_id="kernel",
                    ref_type="products_dir",
                    ref_value=products_dir.name,
                    reason="products directory is required because it owns product definition directories",
                )
            )
            return

        for product_dir in sorted(products_dir.iterdir()):
            if product_dir.is_dir():
                self._load_product(product_dir)

        # Bundle-contributed roots load in the composition root's explicit order, after
        # config_root's own products -- see ConfigLoader's own docstring/__init__. Each entry is
        # already a fully-formed product directory (no further "products/" nesting), so it feeds
        # the same _load_product pass as config_root's own products: duplicate/missing-root/
        # invalid-cross-reference handling is the same single-pass validation either way,
        # independent of which side (kernel or a bundle) contributed a given product_id.
        for product_dir in self.extra_product_roots:
            self._load_product(product_dir)

    def _load_product(self, product_dir: Path) -> None:
        product_file = product_dir / "product.yaml"
        try:
            product_data = self._require_mapping_file(
                product_file,
                config_id=product_dir.name,
                ref_type="product_file",
                ref_value=product_file.name,
                reason="product.yaml is required because it owns the product definition",
            )
            product_id = product_data.get("product_id")
            product_platform = product_data.get("product_platform")
            display_name = product_data.get("display_name")

            self._require_fields(
                product_data,
                required=[
                    "product_id",
                    "product_platform",
                    "display_name",
                    "commercial_admission_enabled",
                    "usage_metrics",
                ],
                not_none_fields=["commercial_admission_enabled", "usage_metrics"],
                noun="Product definition",
                path=product_file,
                config_id=product_id,
            )

            product_id = _parse_nonblank_string_field(
                product_id,
                field_name="product_id",
                file_path=product_file,
                config_id=product_dir.name,
            )
            commercial_admission_enabled = _parse_required_bool_field(
                product_data["commercial_admission_enabled"],
                field_name="commercial_admission_enabled",
                file_path=product_file,
                config_id=product_id,
            )
            usage_metrics = self._parse_usage_metrics(product_data, product_file, product_id)

            self._check_duplicate(
                id_type="product_id",
                id_value=product_id,
                registry=self.products,
                source_kind="product",
                path=product_file,
            )

            self._reject_forbidden_raw_llm_fields(
                payload=product_data,
                file_path=product_file,
                config_kind="Product",
                config_id=product_id,
                recursive=True,
            )

            self.product_dirs[product_id] = product_dir

            if "frontends" in product_data:
                raise InvalidConfigShapeError(
                    product_file,
                    "Frontend definitions must be declared in frontends.yaml; product.yaml must not embed frontends",
                    config_id=product_id,
                    ref_type="frontends",
                    ref_value="product.yaml.frontends",
                )
            if "analytics" in product_data:
                raise InvalidConfigShapeError(
                    product_file,
                    "Analytics definitions must be declared in analytics.yaml; product.yaml must not embed analytics",
                    config_id=product_id,
                    ref_type="analytics",
                    ref_value="product.yaml.analytics",
                )

            self._load_action_configs(product_dir / "action_configs.yaml", product_id)
            self._load_workflows(product_dir / "workflows.yaml", product_id)
            self._load_scenarios(product_dir / "scenarios.yaml", product_id)

            quota_refs = self._load_quotas(product_dir / "quotas.yaml")
            self._load_handoffs(product_dir / "handoffs.yaml")

            frontends = self._load_frontends(product_dir / "frontends.yaml", product_id)
            analytics = self._load_analytics(product_dir / "analytics.yaml", product_id)

            quota_policy_ref = product_data.get("quota_policy_ref")
            if not quota_policy_ref and quota_refs:
                raise InvalidConfigShapeError(
                    product_file,
                    "quota_policy_ref is required when quotas.yaml defines quota policies",
                    config_id=product_id,
                    ref_type="quota_policy_ref",
                    ref_value="<missing>",
                )

            scenarios = product_data.get("scenarios", [])
            if not isinstance(scenarios, list):
                raise InvalidConfigShapeError(
                    product_file,
                    "Expected scenarios to be a list",
                    config_id=product_id,
                )

            self.products[product_id] = ProductDefinition(
                product_id=product_id,
                product_platform=product_platform,
                display_name=display_name,
                commercial_admission_enabled=commercial_admission_enabled,
                usage_metrics=usage_metrics,
                frontends=frontends,
                scenarios=scenarios,
                quota_policy_ref=quota_policy_ref,
                analytics=analytics,
                metadata={"_file_path": str(product_file)},
            )
            self._remember_source("product", product_id, product_file)
        except ConfigError as error:
            self._append_error(error)

    def _parse_usage_metrics(
        self, product_data: dict[str, Any], path: Path, product_id: str
    ) -> tuple[UsageMetricDefinition, ...]:
        declarations = product_data["usage_metrics"]
        if not isinstance(declarations, list):
            raise InvalidConfigShapeError(
                path,
                "usage_metrics must be a list",
                config_id=product_id,
                ref_type="usage_metrics",
                ref_value=type(declarations).__name__,
            )
        metrics: list[UsageMetricDefinition] = []
        for declaration in declarations:
            item = self._require_mapping_entry(
                declaration,
                file_path=path,
                config_id=product_id,
                entry_type="usage metric",
                ref_type="usage_metrics",
            )
            if any(not isinstance(key, str) for key in item):
                raise InvalidConfigShapeError(
                    path,
                    "usage metric field names must be strings",
                    config_id=product_id,
                    ref_type="usage_metrics",
                    ref_value="<non-string field>",
                )
            _reject_unexpected_mapping_keys(
                item,
                allowed_keys={"metric_key", "unit", "enabled"},
                field_name="usage metric",
                file_path=path,
                config_id=product_id,
            )
            self._require_fields(
                item,
                required=["metric_key", "unit", "enabled"],
                not_none_fields=["enabled"],
                noun="Usage metric",
                path=path,
                config_id=product_id,
            )
            metrics.append(
                UsageMetricDefinition(
                    metric_key=_parse_nonblank_string_field(
                        item["metric_key"],
                        field_name="metric_key",
                        file_path=path,
                        config_id=product_id,
                    ),
                    unit=_parse_nonblank_string_field(
                        item["unit"],
                        field_name="unit",
                        file_path=path,
                        config_id=product_id,
                    ),
                    enabled=_parse_required_bool_field(
                        item["enabled"],
                        field_name="enabled",
                        file_path=path,
                        config_id=product_id,
                    ),
                )
            )
        return tuple(metrics)

    def _load_frontends(
        self,
        path: Path,
        product_id: str,
    ) -> list[FrontendDefinition]:
        data = self._require_mapping_file(
            path,
            config_id=product_id,
            ref_type="frontends_file",
            ref_value=path.name,
            reason="frontends.yaml is required because it is the exclusive source of frontend definitions",
        )
        frontends_data = data.get("frontends", [])

        frontends: list[FrontendDefinition] = []
        for frontend_data in frontends_data:
            frontend_data = self._require_mapping_entry(
                frontend_data,
                file_path=path,
                config_id=product_id,
                entry_type="frontend",
                ref_type="frontends_entry",
            )
            frontend_id = frontend_data.get("frontend_id")
            frontend_type = frontend_data.get("type")
            self._require_fields(
                frontend_data,
                required=["frontend_id", "type"],
                noun="Frontend",
                path=path,
                config_id=product_id,
            )

            self._reject_forbidden_raw_llm_fields(
                payload=frontend_data,
                file_path=path,
                config_kind="Frontend",
                config_id=frontend_id,
                recursive=True,
            )

            frontends.append(
                FrontendDefinition(
                    frontend_id=frontend_id,
                    type=parse_enum_value(
                        FrontendType,
                        frontend_type,
                        field_name="frontend type",
                        file_path=path,
                        config_id=frontend_id,
                        ref_type="type",
                    ),
                    enabled=frontend_data.get("enabled", True),
                    metadata={"_file_path": str(path)},
                )
            )
        return frontends

    def _load_analytics(self, path: Path, product_id: str) -> dict[str, Any]:
        if not path.exists():
            return {}
        data = load_yaml_file(path)
        # `client_event_properties` is this product's closed vocabulary for the ANY-17 web.*
        # client-event `mode`/`gap_category` scalar properties -- ClientEventService validates
        # against it instead of a generic shape check, since a shape check alone (e.g. a slug
        # pattern) cannot tell privacy-reviewed categorical values apart from arbitrary content
        # merely re-encoded as a slug. A product that declares nothing here simply cannot use
        # that property at all (the closed set defaults to empty, never to "anything goes").
        if "client_event_properties" in data:
            client_event_properties = data["client_event_properties"]
            # An explicit `client_event_properties: null` (as opposed to omitting the key
            # entirely) is not a mapping either, so this is already covered by the isinstance
            # check below -- deliberately not special-cased as "same as absent", since `.get(key,
            # {})` at the ClientEventService call site only substitutes its default for a
            # genuinely *absent* key, not one present with value None. Treating null as "no
            # vocabulary declared" here would leave that None sitting in product.analytics and
            # crash `_is_allowed_property_value()`'s `.get()` call on it at request time instead
            # of failing here, at config-load time, with a clear error.
            if not isinstance(client_event_properties, Mapping):
                raise InvalidConfigShapeError(
                    path,
                    "client_event_properties must be a mapping of property name to a list of "
                    "allowed values",
                    config_id=product_id,
                    ref_type="client_event_properties",
                )
            for property_name, allowed_values in client_event_properties.items():
                if property_name not in CLIENT_EVENT_CATEGORICAL_PROPERTY_KEYS:
                    raise InvalidConfigShapeError(
                        path,
                        f"client_event_properties.{property_name} is not a categorical "
                        "client-event property (expected one of "
                        f"{sorted(CLIENT_EVENT_CATEGORICAL_PROPERTY_KEYS)})",
                        config_id=product_id,
                        ref_type="client_event_properties",
                        ref_value=str(property_name),
                    )
                if not isinstance(allowed_values, list) or not all(
                    isinstance(value, str) and value for value in allowed_values
                ):
                    raise InvalidConfigShapeError(
                        path,
                        f"client_event_properties.{property_name} must be a list of non-empty "
                        "strings",
                        config_id=product_id,
                        ref_type="client_event_properties",
                        ref_value=str(property_name),
                    )
        return data

    def _load_action_configs(self, path: Path, product_id: str) -> None:
        try:
            data = self._require_product_mapping_file(
                path,
                product_id=product_id,
                ref_type="action_configs_file",
                reason="action_configs.yaml is required because it owns action configuration definitions",
            )
            for config_data in data.get("action_configs", []):
                config_id = config_data.get("action_config_id")
                action_type = config_data.get("action_type")
                prompt_ref = config_data.get("prompt_ref")
                provider_policy_ref = config_data.get("provider_policy_ref")
                metadata = config_data.get("metadata", {})

                self._require_fields(
                    config_data,
                    required=[
                        "action_config_id",
                        "action_type",
                        "prompt_ref",
                        "provider_policy_ref",
                    ],
                    noun="Action config",
                    path=path,
                )

                self._check_duplicate(
                    id_type="action_config_id",
                    id_value=config_id,
                    registry=self.action_configurations,
                    source_kind="action_config",
                    path=path,
                )

                self._reject_forbidden_raw_llm_fields(
                    payload=config_data,
                    file_path=path,
                    config_kind="Action",
                    config_id=config_id,
                    recursive=True,
                )

                if not isinstance(metadata, dict):
                    raise InvalidConfigShapeError(
                        path,
                        "Action config metadata must be a dictionary object",
                        config_id=config_id,
                        ref_type="metadata",
                        ref_value=str(metadata),
                    )

                self.action_configurations[config_id] = ActionConfiguration(
                    action_config_id=config_id,
                    action_type=action_type,
                    prompt_ref=prompt_ref,
                    provider_policy_ref=provider_policy_ref,
                    metadata={**metadata, "_file_path": str(path)},
                )
                self._remember_source("action_config", config_id, path)
        except ConfigError as error:
            self._append_error(error)

    def _load_workflows(self, path: Path, product_id: str) -> None:
        try:
            data = self._require_product_mapping_file(
                path,
                product_id=product_id,
                ref_type="workflows_file",
                reason="workflows.yaml is required because it owns workflow definitions",
            )
            for workflow_data in data.get("workflows", []):
                workflow_id = workflow_data.get("workflow_id")
                version = workflow_data.get("version")
                input_schema_ref = workflow_data.get("input_schema_ref")
                output_schema_ref = workflow_data.get("output_schema_ref")

                self._require_fields(
                    workflow_data,
                    required=["workflow_id", "version", "input_schema_ref", "output_schema_ref"],
                    not_none_fields=["version"],
                    noun="Workflow",
                    path=path,
                )

                self._check_duplicate(
                    id_type="workflow_id",
                    id_value=workflow_id,
                    registry=self.workflows,
                    source_kind="workflow",
                    path=path,
                )

                self._reject_forbidden_raw_llm_fields(
                    payload=workflow_data,
                    file_path=path,
                    config_kind="Workflow",
                    config_id=workflow_id,
                    recursive=True,
                )

                steps: list[WorkflowStepDefinition] = []
                for step_data in workflow_data.get("steps", []):
                    step_id = step_data.get("step_id")
                    action_config_id = step_data.get("action_config_id")
                    self._require_fields(
                        step_data,
                        required=["step_id", "action_config_id"],
                        noun="Workflow step",
                        path=path,
                        config_id=workflow_id,
                    )

                    self._reject_forbidden_raw_llm_fields(
                        payload=step_data,
                        file_path=path,
                        config_kind="Workflow",
                        config_id=workflow_id,
                        recursive=True,
                    )

                    if any(existing.step_id == step_id for existing in steps):
                        raise InvalidConfigShapeError(
                            path,
                            f"Workflow step_id must be unique within a workflow: {step_id}",
                            config_id=workflow_id,
                            ref_type="step_id",
                            ref_value=step_id,
                        )

                    retry_count = step_data.get("retry_count", 0)
                    try:
                        validate_step_contract(
                            step_id=step_id,
                            prior_step_ids=tuple(existing.step_id for existing in steps),
                            input_mapping=step_data.get("input_mapping", {}),
                            output_mapping=step_data.get("output_mapping", {}),
                            when=step_data.get("when"),
                            retry_count=retry_count,
                        )
                    except WorkflowStepContractValidationError as exc:
                        raise InvalidConfigShapeError(
                            path,
                            str(exc),
                            config_id=workflow_id,
                            ref_type="step_id",
                            ref_value=step_id,
                        ) from exc

                    steps.append(
                        WorkflowStepDefinition(
                            step_id=step_id,
                            action_config_id=action_config_id,
                            input_mapping=step_data.get("input_mapping", {}),
                            output_mapping=step_data.get("output_mapping", {}),
                            when=step_data.get("when"),
                            retry_count=retry_count,
                            metadata={"_file_path": str(path)},
                        )
                    )

                self.workflows[workflow_id] = WorkflowDefinition(
                    workflow_id=workflow_id,
                    version=version,
                    input_schema_ref=input_schema_ref,
                    output_schema_ref=output_schema_ref,
                    steps=steps,
                    metadata={"_file_path": str(path)},
                )
                self._remember_source("workflow", workflow_id, path)
        except ConfigError as error:
            self._append_error(error)

    def _load_scenarios(self, path: Path, product_id: str) -> None:
        try:
            data = self._require_product_mapping_file(
                path,
                product_id=product_id,
                ref_type="scenarios_file",
                reason="scenarios.yaml is required because it owns scenario definitions",
            )
            for scenario_data in data.get("scenarios", []):
                scenario_id = scenario_data.get("scenario_id")
                version = scenario_data.get("version")
                workflow_id = scenario_data.get("workflow_id")

                self._require_fields(
                    scenario_data,
                    required=["scenario_id", "version", "workflow_id"],
                    not_none_fields=["version"],
                    noun="Scenario",
                    path=path,
                )

                self._check_duplicate(
                    id_type="scenario_id",
                    id_value=scenario_id,
                    registry=self.scenarios,
                    source_kind="scenario",
                    path=path,
                )

                self._reject_forbidden_raw_llm_fields(
                    payload=scenario_data,
                    file_path=path,
                    config_kind="Scenario",
                    config_id=scenario_id,
                    recursive=True,
                )

                paid_metric_key = scenario_data.get("paid_metric_key")
                if paid_metric_key is not None:
                    paid_metric_key = _parse_nonblank_string_field(
                        paid_metric_key,
                        field_name="paid_metric_key",
                        file_path=path,
                        config_id=scenario_id,
                    )

                self.scenarios[scenario_id] = ScenarioDefinition(
                    scenario_id=scenario_id,
                    version=version,
                    workflow_id=workflow_id,
                    paid_metric_key=paid_metric_key,
                    allowed_next_actions=scenario_data.get("allowed_next_actions", []),
                    metadata={"_file_path": str(path)},
                    internal_only=_parse_optional_bool_field(
                        scenario_data.get("internal_only"),
                        field_name="internal_only",
                        file_path=path,
                        config_id=scenario_id,
                    ),
                )
                self._remember_source("scenario", scenario_id, path)
        except ConfigError as error:
            self._append_error(error)

    def _load_quotas(self, path: Path) -> list[str]:
        if not path.exists():
            return []

        quota_refs: list[str] = []
        try:
            data = load_yaml_file(path)
            for quota_data in data.get("quota_policies", []):
                quota_id = quota_data.get("quota_policy_id")
                unit = quota_data.get("unit")
                limit_count = quota_data.get("limit_count")
                period = quota_data.get("period")
                dimension = quota_data.get("dimension")

                self._require_fields(
                    quota_data,
                    required=["quota_policy_id", "limit_count", "unit", "period", "dimension"],
                    not_none_fields=["limit_count"],
                    noun="Quota policy",
                    path=path,
                )

                self._check_duplicate(
                    id_type="quota_policy_id",
                    id_value=quota_id,
                    registry=self.quotas,
                    source_kind="quota_policy",
                    path=path,
                )

                self.quotas[quota_id] = QuotaPolicy(
                    quota_policy_id=quota_id,
                    unit=parse_enum_value(
                        QuotaUnit,
                        unit,
                        field_name="quota unit",
                        file_path=path,
                        config_id=quota_id,
                        ref_type="unit",
                    ),
                    limit_count=limit_count,
                    period=parse_enum_value(
                        QuotaPeriod,
                        period,
                        field_name="quota period",
                        file_path=path,
                        config_id=quota_id,
                        ref_type="period",
                    ),
                    dimension=parse_enum_value(
                        QuotaDimension,
                        dimension,
                        field_name="quota dimension",
                        file_path=path,
                        config_id=quota_id,
                        ref_type="dimension",
                    ),
                    metadata={"_file_path": str(path)},
                )
                self._remember_source("quota_policy", quota_id, path)
                quota_refs.append(quota_id)
        except ConfigError as error:
            self._append_error(error)

        return quota_refs

    def _load_handoffs(self, path: Path) -> None:
        if not path.exists():
            return

        try:
            data = load_yaml_file(path)
            for handoff_data in data.get("handoffs", []):
                handoff_id = handoff_data.get("handoff_id")
                source_product_id = handoff_data.get("source_product_id")
                source_scenario_id = handoff_data.get("source_scenario_id")
                target_product_id = handoff_data.get("target_product_id")
                target_frontend_id = handoff_data.get("target_frontend_id")
                target_scenario_id = handoff_data.get("target_scenario_id")
                target_start_policy = handoff_data.get("target_start_policy")
                consent_required = handoff_data.get("consent_required")
                self._require_fields(
                    handoff_data,
                    required=[
                        "handoff_id",
                        "source_product_id",
                        "source_scenario_id",
                        "target_product_id",
                        "target_frontend_id",
                        "target_scenario_id",
                        "target_start_policy",
                    ],
                    noun="Handoff",
                    path=path,
                )
                context_mapping = _handoff_mapping(
                    handoff_data.get("context_mapping"),
                    field_name="context_mapping",
                    path=path,
                    config_id=handoff_id,
                    ref_type="context_mapping",
                    ref_value=_stringify_config_value(handoff_data.get("context_mapping")),
                    allow_literal=True,
                )
                preview_mapping = _handoff_mapping(
                    handoff_data.get("preview_mapping"),
                    field_name="preview_mapping",
                    path=path,
                    config_id=handoff_id,
                    ref_type="preview_mapping",
                    ref_value=_stringify_config_value(handoff_data.get("preview_mapping")),
                    allow_literal=False,
                )

                preview_readiness = handoff_data.get("preview_readiness", False)
                if type(preview_readiness) is not bool:
                    raise InvalidConfigShapeError(path, "Handoff preview_readiness must be a boolean")
                if preview_readiness and any(
                    target.split(".")[0] == "presentation" for target in preview_mapping
                ):
                    raise InvalidConfigShapeError(
                        path, "Handoff readiness presentation conflicts with preview_mapping"
                    )

                if consent_required is not True:
                    raise InvalidConfigShapeError(
                        path,
                        "MVP-A handoffs must explicitly set consent_required: true",
                    )
                if not context_mapping or not preview_mapping:
                    raise InvalidConfigShapeError(
                        path,
                        "Handoff context_mapping and preview_mapping must be non-empty",
                    )

                self._check_duplicate(
                    id_type="handoff_id",
                    id_value=handoff_id,
                    registry=self.handoffs,
                    source_kind="handoff",
                    path=path,
                )

                self.handoffs[handoff_id] = HandoffDefinition(
                    handoff_id=handoff_id,
                    source_product_id=source_product_id,
                    source_scenario_id=source_scenario_id,
                    target_product_id=target_product_id,
                    target_frontend_id=target_frontend_id,
                    target_scenario_id=target_scenario_id,
                    target_start_policy=parse_enum_value(
                        HandoffStartPolicy,
                        target_start_policy,
                        field_name="handoff target_start_policy",
                        file_path=path,
                        config_id=handoff_id,
                        ref_type="target_start_policy",
                    ),
                    consent_required=True,
                    context_mapping=context_mapping,
                    preview_mapping=preview_mapping,
                    preview_readiness=preview_readiness,
                    metadata={"_file_path": str(path)},
                )
                self._remember_source("handoff", handoff_id, path)
        except ConfigError as error:
            self._append_error(error)

    def _load_prompts(self) -> None:
        for product_id, product_dir in sorted(self.product_dirs.items()):
            manifest_path = product_dir / "prompts.yaml"
            try:
                data = self._require_mapping_file(
                    manifest_path,
                    config_id=product_id,
                    ref_type="prompt_manifest",
                    ref_value=manifest_path.name,
                    reason="prompts.yaml is required because it owns prompt definitions",
                )
                for prompt_data in data.get("prompts", []):
                    prompt_data = self._require_mapping_entry(
                        prompt_data,
                        file_path=manifest_path,
                        config_id=product_id,
                        entry_type="prompt manifest",
                        ref_type="prompt_manifest_entry",
                    )
                    prompt_ref = prompt_data.get("prompt_ref")
                    template_path = prompt_data.get("template_path")
                    version = prompt_data.get("version")
                    output_schema_ref = prompt_data.get("output_schema_ref")
                    input_variables = prompt_data.get("input_variables")

                    self._require_fields(
                        prompt_data,
                        required=[
                            "prompt_ref",
                            "template_path",
                            "version",
                            "output_schema_ref",
                            "input_variables",
                        ],
                        not_none_fields=["version", "input_variables"],
                        noun="Prompt manifest entry",
                        path=manifest_path,
                        config_id=prompt_ref or product_id,
                    )

                    self._check_duplicate(
                        id_type="prompt_ref",
                        id_value=prompt_ref,
                        registry=self.prompts,
                        source_kind="prompt",
                        path=manifest_path,
                    )

                    input_variables = self._require_string_list_field(
                        input_variables,
                        file_path=manifest_path,
                        config_id=prompt_ref,
                        field_name="input_variables",
                    )

                    asset_path = product_dir / template_path
                    self._require_file(
                        asset_path,
                        reason=f"Prompt asset referenced from {manifest_path} was not found",
                        config_id=prompt_ref,
                        ref_type="prompt_asset",
                        ref_value=template_path,
                    )

                    with asset_path.open("r", encoding="utf-8") as handle:
                        raw_content = handle.read()

                    prompt_metadata, content = _split_prompt_front_matter(
                        asset_path,
                        raw_content,
                    )
                    self._reject_forbidden_raw_llm_fields(
                        payload=prompt_metadata,
                        file_path=asset_path,
                        config_kind="Prompt",
                        config_id=prompt_ref,
                        recursive=True,
                    )

                    self.prompts[prompt_ref] = PromptDefinition(
                        prompt_ref=prompt_ref,
                        version=version,
                        content=content,
                        input_variables=input_variables,
                        output_schema_ref=output_schema_ref,
                        metadata={
                            "_file_path": str(asset_path),
                            "_manifest_path": str(manifest_path),
                            "template_path": template_path,
                        },
                    )
                    self._remember_source("prompt", prompt_ref, asset_path)
            except ConfigError as error:
                self._append_error(error)

    def _load_schemas(self) -> None:
        self._load_schema_manifest(
            owner_id="kernel",
            manifest_path=self.config_root / "schemas.yaml",
            base_dir=self.config_root,
        )

        for product_id, product_dir in sorted(self.product_dirs.items()):
            self._load_schema_manifest(
                owner_id=product_id,
                manifest_path=product_dir / "schemas.yaml",
                base_dir=product_dir,
            )

    def _load_schema_manifest(
        self,
        *,
        owner_id: str,
        manifest_path: Path,
        base_dir: Path,
    ) -> None:
        try:
            data = self._require_mapping_file(
                manifest_path,
                config_id=owner_id,
                ref_type="schema_manifest",
                ref_value=manifest_path.name,
                reason="schemas.yaml is required because it owns schema definitions",
            )
            for schema_data in data.get("schemas", []):
                schema_data = self._require_mapping_entry(
                    schema_data,
                    file_path=manifest_path,
                    config_id=owner_id,
                    entry_type="schema manifest",
                    ref_type="schema_manifest_entry",
                )
                schema_ref = schema_data.get("schema_ref")
                version = schema_data.get("version")
                file_path_value = schema_data.get("file_path")

                self._require_fields(
                    schema_data,
                    required=["schema_ref", "version", "file_path"],
                    not_none_fields=["version"],
                    noun="Schema manifest entry",
                    path=manifest_path,
                    config_id=schema_ref or owner_id,
                )

                self._check_duplicate(
                    id_type="schema_ref",
                    id_value=schema_ref,
                    registry=self.schemas,
                    source_kind="schema",
                    path=manifest_path,
                )

                asset_path = base_dir / file_path_value
                schema = self._require_json_file(
                    asset_path,
                    reason=f"Schema asset referenced from {manifest_path} was not found",
                    config_id=schema_ref,
                    ref_type="schema_asset",
                    ref_value=file_path_value,
                )
                try:
                    validator_for(schema).check_schema(schema)
                except SchemaError as exc:
                    raise InvalidConfigShapeError(
                        asset_path,
                        "JSON Schema is invalid",
                        config_id=schema_ref,
                        ref_type="schema_asset",
                        ref_value=file_path_value,
                    ) from exc
                self.schemas[schema_ref] = SchemaDefinition(
                    schema_ref=schema_ref,
                    version=version,
                    schema=schema,
                    metadata={
                        "_file_path": str(asset_path),
                        "_manifest_path": str(manifest_path),
                        "file_path": file_path_value,
                    },
                )
                self._remember_source("schema", schema_ref, asset_path)
        except ConfigError as error:
            self._append_error(error)

    def _validate_usage_metric_uniqueness(self) -> None:
        metric_sources: dict[str, Path] = {}
        for product_id, product in self.products.items():
            path = self._source_for("product", product_id, self.config_root)
            for metric in product.usage_metrics:
                if metric.metric_key in metric_sources:
                    self._append_error(
                        DuplicateConfigIdError(
                            "metric_key", metric.metric_key, metric_sources[metric.metric_key], path
                        )
                    )
                else:
                    metric_sources[metric.metric_key] = path

    def _validate_paid_metric_bindings(self) -> None:
        for product_id, product in self.products.items():
            owned_metrics = {metric.metric_key: metric for metric in product.usage_metrics}
            for scenario_id in product.scenarios:
                scenario = self.scenarios.get(scenario_id)
                if scenario is not None and scenario.paid_metric_key is not None:
                    self._validate_reference(
                        config_id=scenario_id,
                        file_path=self._source_for("scenario", scenario_id, self.config_root),
                        ref_type="paid_metric_key",
                        ref_value=scenario.paid_metric_key,
                        target_registry=owned_metrics,
                        target_type=f"product {product_id} usage metric",
                    )

    def _validate_cross_references(self) -> None:
        self._validate_usage_metric_uniqueness()
        self._validate_paid_metric_bindings()
        for action_type, action_def in self.action_definitions.items():
            source_path = self._source_for(
                "action_definition",
                action_type,
                self.config_root / "action_definitions",
            )
            self._validate_schema_ref(
                config_id=action_type,
                file_path=source_path,
                ref_type="input_schema_ref",
                ref_value=action_def.input_schema_ref,
            )
            self._validate_schema_ref(
                config_id=action_type,
                file_path=source_path,
                ref_type="output_schema_ref",
                ref_value=action_def.output_schema_ref,
            )

        for policy_id, provider_policy in self.provider_policies.items():
            if provider_policy.fallback_policy is None:
                continue
            source_path = self._source_for(
                "provider_policy",
                policy_id,
                self.config_root / "provider_policies.yaml",
            )
            self._validate_reference(
                config_id=policy_id,
                file_path=source_path,
                ref_type="fallback_policy",
                ref_value=provider_policy.fallback_policy,
                target_registry=self.provider_policies,
                target_type="provider_policy",
            )

        for config_id, action_config in self.action_configurations.items():
            source_path = self._source_for(
                "action_config",
                config_id,
                self.config_root,
            )
            self._validate_reference(
                config_id=config_id,
                file_path=source_path,
                ref_type="action_type",
                ref_value=action_config.action_type,
                target_registry=self.action_definitions,
                target_type="action_definition",
            )
            self._validate_reference(
                config_id=config_id,
                file_path=source_path,
                ref_type="prompt_ref",
                ref_value=action_config.prompt_ref,
                target_registry=self.prompts,
                target_type="prompt",
            )
            self._validate_reference(
                config_id=config_id,
                file_path=source_path,
                ref_type="provider_policy_ref",
                ref_value=action_config.provider_policy_ref,
                target_registry=self.provider_policies,
                target_type="provider_policy",
            )
            enabled = action_config.metadata.get("contextual_language_review", False)
            generation = self.provider_policies.get(action_config.provider_policy_ref)
            try:
                if not isinstance(enabled, bool):
                    raise ValueError("contextual_language_review must be a boolean")
                if enabled and generation is not None:
                    resolve_contextual_review(
                        generation, self.provider_policies, self.prompts, self.schemas,
                    )
            except ValueError as exc:
                self._append_error(InvalidConfigShapeError(
                    source_path, str(exc), config_id=config_id,
                    ref_type="contextual_language_review",
                ))

        for workflow_id, workflow in self.workflows.items():
            source_path = self._source_for("workflow", workflow_id, self.config_root)
            self._validate_schema_ref(
                config_id=workflow_id,
                file_path=source_path,
                ref_type="input_schema_ref",
                ref_value=workflow.input_schema_ref,
            )
            self._validate_schema_ref(
                config_id=workflow_id,
                file_path=source_path,
                ref_type="output_schema_ref",
                ref_value=workflow.output_schema_ref,
            )
            for step in workflow.steps:
                self._validate_reference(
                    config_id=workflow_id,
                    file_path=source_path,
                    ref_type="action_config_id",
                    ref_value=step.action_config_id,
                    target_registry=self.action_configurations,
                    target_type="action_configuration",
                )

        for scenario_id, scenario in self.scenarios.items():
            source_path = self._source_for("scenario", scenario_id, self.config_root)
            self._validate_reference(
                config_id=scenario_id,
                file_path=source_path,
                ref_type="workflow_id",
                ref_value=scenario.workflow_id,
                target_registry=self.workflows,
                target_type="workflow",
            )

        for product_id, product in self.products.items():
            source_path = self._source_for("product", product_id, self.config_root)
            for scenario_id in product.scenarios:
                self._validate_reference(
                    config_id=product_id,
                    file_path=source_path,
                    ref_type="scenario_id",
                    ref_value=scenario_id,
                    target_registry=self.scenarios,
                    target_type="scenario",
                )
            if product.quota_policy_ref:
                self._validate_reference(
                    config_id=product_id,
                    file_path=source_path,
                    ref_type="quota_policy_ref",
                    ref_value=product.quota_policy_ref,
                    target_registry=self.quotas,
                    target_type="quota_policy",
                )

        for handoff_id, handoff in self.handoffs.items():
            source_path = self._source_for("handoff", handoff_id, self.config_root)
            self._validate_reference(
                config_id=handoff_id,
                file_path=source_path,
                ref_type="source_product_id",
                ref_value=handoff.source_product_id,
                target_registry=self.products,
                target_type="product",
            )
            self._validate_reference(
                config_id=handoff_id,
                file_path=source_path,
                ref_type="target_product_id",
                ref_value=handoff.target_product_id,
                target_registry=self.products,
                target_type="product",
            )
            self._validate_reference(
                config_id=handoff_id,
                file_path=source_path,
                ref_type="source_scenario_id",
                ref_value=handoff.source_scenario_id,
                target_registry=self.scenarios,
                target_type="scenario",
            )
            source_product = self.products.get(handoff.source_product_id)
            target_product = self.products.get(handoff.target_product_id)
            if (
                source_product is not None
                and handoff.source_scenario_id not in source_product.scenarios
            ):
                self._append_error(
                    InvalidConfigShapeError(
                        source_path,
                        f"Handoff source scenario is not owned by product: {handoff_id}",
                        config_id=handoff_id,
                        ref_type="source_scenario_id",
                        ref_value=handoff.source_scenario_id,
                    )
                )
            if target_product is not None:
                if handoff.target_scenario_id not in target_product.scenarios:
                    self._append_error(
                        InvalidConfigShapeError(
                            source_path,
                            f"Handoff target scenario is not owned by product: {handoff_id}",
                            config_id=handoff_id,
                            ref_type="target_scenario_id",
                            ref_value=handoff.target_scenario_id,
                        )
                    )
                enabled_frontends = {
                    frontend.frontend_id
                    for frontend in target_product.frontends
                    if frontend.enabled
                }
                if handoff.target_frontend_id not in enabled_frontends:
                    self._append_error(
                        InvalidConfigShapeError(
                            source_path,
                            f"Handoff target frontend is not enabled: {handoff.target_frontend_id}",
                            config_id=handoff_id,
                            ref_type="target_frontend_id",
                            ref_value=handoff.target_frontend_id,
                        )
                    )
            self._validate_reference(
                config_id=handoff_id,
                file_path=source_path,
                ref_type="target_scenario_id",
                ref_value=handoff.target_scenario_id,
                target_registry=self.scenarios,
                target_type="scenario",
            )

        for prompt_ref, prompt in self.prompts.items():
            source_path = self._source_for("prompt", prompt_ref, self.config_root)
            self._validate_schema_ref(
                config_id=prompt_ref,
                file_path=source_path,
                ref_type="output_schema_ref",
                ref_value=prompt.output_schema_ref,
            )

    def _validate_reference(
        self,
        *,
        config_id: str,
        file_path: Path,
        ref_type: str,
        ref_value: str,
        target_registry: dict[str, Any],
        target_type: str,
    ) -> None:
        if ref_value in target_registry:
            return
        self._append_error(
            BrokenReferenceError(
                ref_type=ref_type,
                ref_value=ref_value,
                config_id=config_id,
                file_path=file_path,
                target_type=target_type,
            )
        )

    def _validate_schema_ref(
        self,
        *,
        config_id: str,
        file_path: Path,
        ref_type: str,
        ref_value: str,
    ) -> None:
        self._validate_reference(
            config_id=config_id,
            file_path=file_path,
            ref_type=ref_type,
            ref_value=ref_value,
            target_registry=self.schemas,
            target_type="schema",
        )
