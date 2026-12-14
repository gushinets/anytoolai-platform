"""Resolve the configured contextual-review dependency at load time and execution time."""

from collections.abc import Mapping

from anytoolai_platform_core.config.registry import PromptDefinition, SchemaDefinition
from anytoolai_platform_core.providers.models import ProviderPolicy

REVIEW_PROMPT_REF = "kernel_demo.language_literal_review.v1"
REVIEW_SCHEMA_REF = "kernel.schemas.language_literal_review_output_v1"


def resolve_contextual_review(
    generation: ProviderPolicy,
    policies: Mapping[str, ProviderPolicy],
    prompts: Mapping[str, PromptDefinition],
    schemas: Mapping[str, SchemaDefinition],
) -> tuple[ProviderPolicy, PromptDefinition, SchemaDefinition]:
    ref = generation.metadata.get("contextual_review_policy_ref")
    reviewer = policies.get(ref) if isinstance(ref, str) else None
    if reviewer is None:
        raise ValueError(f"{generation.provider_policy_ref}: missing contextual review policy")
    if reviewer.provider != generation.provider:
        raise ValueError(
            f"{generation.provider_policy_ref}: incompatible contextual review provider"
        )
    if (
        reviewer.fallback_policy is not None
        or reviewer.retry_policy.transport.max_attempts != 1
        or reviewer.retry_policy.transport.litellm_num_retries_per_attempt != 0
        or reviewer.retry_policy.validation.max_attempts != 1
    ):
        raise ValueError(f"{reviewer.provider_policy_ref}: contextual review requires one call")
    required_cap = generation.retry_policy.hard_limits.max_physical_provider_calls_per_action + 1
    if reviewer.retry_policy.hard_limits.max_physical_provider_calls_per_action < required_cap:
        raise ValueError(
            f"{reviewer.provider_policy_ref}: insufficient contextual review call budget"
        )

    return reviewer, *contextual_review_definitions(prompts, schemas)


def contextual_review_definitions(
    prompts: Mapping[str, PromptDefinition],
    schemas: Mapping[str, SchemaDefinition],
) -> tuple[PromptDefinition, SchemaDefinition]:
    prompt = prompts.get(REVIEW_PROMPT_REF)
    schema = schemas.get(REVIEW_SCHEMA_REF)
    if (
        prompt is None
        or not prompt.content.strip()
        or prompt.output_schema_ref != REVIEW_SCHEMA_REF
    ):
        raise ValueError("missing or incompatible review prompt")
    if schema is None:
        raise ValueError("missing contextual review schema")
    return prompt, schema
