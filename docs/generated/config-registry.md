# Config Registry

<!-- Generated file. Do not edit by hand. -->
Canonical source: configs/kernel via ConfigLoader.

## Tenants

- anytoolai

## Regions

- ru

## Provider policies

| provider_policy_ref | provider | model | temperature | timeout_seconds | retry_policy | fallback_policy | structured_output_mode | schema_version |
|---|---|---|---|---|---|---|---|---|
| default_fake_provider_v1 | fake | fake-json-v1 | 0.0 | 30 | hard_limits.max_physical_provider_calls_per_action=1, transport.litellm_num_retries_per_attempt=0, transport.max_attempts=1, transport.owner=fake_adapter, validation.max_attempts=1, validation.owner=pydanticai | none | json_schema | 1 |
| default_text_generation_v1 | litellm | anytoolai.default_text | 1.0 | 60 | hard_limits.max_physical_provider_calls_per_action=4, transport.litellm_num_retries_per_attempt=0, transport.max_attempts=2, transport.owner=litellm, validation.max_attempts=2, validation.owner=pydanticai | none | json_schema | 1 |
| language_literal_review_fake_v1 | fake | fake-json-v1 | 0.0 | 30 | hard_limits.max_physical_provider_calls_per_action=2, transport.litellm_num_retries_per_attempt=0, transport.max_attempts=1, transport.owner=fake_adapter, validation.max_attempts=1, validation.owner=pydanticai | none | json_schema | 1 |
| language_literal_review_v1 | litellm | anytoolai.language_review | 1.0 | 60 | hard_limits.max_physical_provider_calls_per_action=5, transport.litellm_num_retries_per_attempt=0, transport.max_attempts=1, transport.owner=litellm, validation.max_attempts=1, validation.owner=pydanticai | none | json_schema | 1 |
| sol_text_generation_v1 | litellm | anytoolai.sol_text | 1.0 | 60 | hard_limits.max_physical_provider_calls_per_action=4, transport.litellm_num_retries_per_attempt=0, transport.max_attempts=2, transport.owner=litellm, validation.max_attempts=2, validation.owner=pydanticai | none | json_schema | 1 |

## Action definitions

- document.generate_from_template
- text.compare_and_classify
- text.compose_persuasive_text
- text.compose_reply
- text.detect_issues_by_taxonomy
- text.extract_structured_fields
- text.generate_clarifying_questions
- text.generate_gap_rewrites
- text.score_match_by_rubric
- text.score_multidimensional_axes
- text.synthesize_angle

## Action configurations

| action_config_id | action_type | prompt_ref | provider_policy_ref | schema_version |
|---|---|---|---|---|
| kernel_demo.compare_and_classify_live_v1 | text.compare_and_classify | kernel_demo.compare_and_classify.v1 | default_text_generation_v1 | 1 |
| kernel_demo.compare_and_classify_v1 | text.compare_and_classify | kernel_demo.compare_and_classify.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.compose_persuasive_text_live_v1 | text.compose_persuasive_text | kernel_demo.compose_persuasive_text.v1 | default_text_generation_v1 | 1 |
| kernel_demo.compose_persuasive_text_v1 | text.compose_persuasive_text | kernel_demo.compose_persuasive_text.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.compose_reply_live_v1 | text.compose_reply | kernel_demo.compose_reply.v1 | default_text_generation_v1 | 1 |
| kernel_demo.compose_reply_v1 | text.compose_reply | kernel_demo.compose_reply.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.detect_issues_live_v1 | text.detect_issues_by_taxonomy | kernel_demo.detect_issues.v1 | default_text_generation_v1 | 1 |
| kernel_demo.detect_issues_v1 | text.detect_issues_by_taxonomy | kernel_demo.detect_issues.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.extract_structured_fields_live_v1 | text.extract_structured_fields | kernel_demo.extract_structured_fields.v1 | default_text_generation_v1 | 1 |
| kernel_demo.extract_structured_fields_v1 | text.extract_structured_fields | kernel_demo.extract_structured_fields.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.generate_clarifying_questions_live_v1 | text.generate_clarifying_questions | kernel_demo.generate_clarifying_questions.v1 | default_text_generation_v1 | 1 |
| kernel_demo.generate_clarifying_questions_v1 | text.generate_clarifying_questions | kernel_demo.generate_clarifying_questions.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.generate_gap_rewrites_live_v1 | text.generate_gap_rewrites | kernel_demo.generate_gap_rewrites.v1 | default_text_generation_v1 | 1 |
| kernel_demo.generate_gap_rewrites_v1 | text.generate_gap_rewrites | kernel_demo.generate_gap_rewrites.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.generate_report_live_v1 | document.generate_from_template | kernel_demo.generate_report.v1 | default_text_generation_v1 | 1 |
| kernel_demo.generate_report_v1 | document.generate_from_template | kernel_demo.generate_report.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.score_match_by_rubric_live_v1 | text.score_match_by_rubric | kernel_demo.score_match_by_rubric.v1 | default_text_generation_v1 | 1 |
| kernel_demo.score_match_by_rubric_v1 | text.score_match_by_rubric | kernel_demo.score_match_by_rubric.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.score_multidimensional_axes_live_v1 | text.score_multidimensional_axes | kernel_demo.score_multidimensional_axes.v1 | default_text_generation_v1 | 1 |
| kernel_demo.score_multidimensional_axes_v1 | text.score_multidimensional_axes | kernel_demo.score_multidimensional_axes.v1 | default_fake_provider_v1 | 1 |
| kernel_demo.synthesize_angle_live_v1 | text.synthesize_angle | kernel_demo.synthesize_angle.v1 | default_text_generation_v1 | 1 |
| kernel_demo.synthesize_angle_v1 | text.synthesize_angle | kernel_demo.synthesize_angle.v1 | default_fake_provider_v1 | 1 |

## Workflows

- kernel_demo.atom_lab_a01_v1
- kernel_demo.atom_lab_a02_v1
- kernel_demo.atom_lab_a03_v1
- kernel_demo.atom_lab_a04_v1
- kernel_demo.atom_lab_a05_v1
- kernel_demo.atom_lab_a06_v1
- kernel_demo.atom_lab_a07_v1
- kernel_demo.atom_lab_a08_v1
- kernel_demo.atom_lab_a09_v1
- kernel_demo.atom_lab_a10_v1
- kernel_demo.atom_lab_a11_v1
- kernel_demo.composite_analyze_and_clarify_live_v1
- kernel_demo.composite_analyze_and_clarify_v1
- kernel_demo.composite_evaluate_match_live_v1
- kernel_demo.composite_evaluate_match_v1
- kernel_demo.composite_shape_and_write_live_v1
- kernel_demo.composite_shape_and_write_v1
- kernel_demo.conditional_skip_extract_v1
- kernel_demo.detect_questions_v1
- kernel_demo.extract_detect_report_v1
- kernel_demo.handoff_smoke_source_extract_v1
- kernel_demo.retry_extract_v1
- kernel_demo.single_action_compare_and_classify_live_v1
- kernel_demo.single_action_compare_and_classify_v1
- kernel_demo.single_action_compose_persuasive_text_live_v1
- kernel_demo.single_action_compose_persuasive_text_v1
- kernel_demo.single_action_compose_reply_live_v1
- kernel_demo.single_action_compose_reply_v1
- kernel_demo.single_action_detect_issues_live_v1
- kernel_demo.single_action_detect_issues_v1
- kernel_demo.single_action_extract_live_v1
- kernel_demo.single_action_extract_v1
- kernel_demo.single_action_generate_clarifying_questions_live_v1
- kernel_demo.single_action_generate_clarifying_questions_v1
- kernel_demo.single_action_generate_gap_rewrites_live_v1
- kernel_demo.single_action_generate_gap_rewrites_v1
- kernel_demo.single_action_generate_report_live_v1
- kernel_demo.single_action_generate_report_v1
- kernel_demo.single_action_score_match_by_rubric_live_v1
- kernel_demo.single_action_score_match_by_rubric_v1
- kernel_demo.single_action_score_multidimensional_axes_live_v1
- kernel_demo.single_action_score_multidimensional_axes_v1
- kernel_demo.single_action_synthesize_angle_live_v1
- kernel_demo.single_action_synthesize_angle_v1

## Scenarios

- kernel_demo.atom_lab_a01_v1
- kernel_demo.atom_lab_a02_v1
- kernel_demo.atom_lab_a03_v1
- kernel_demo.atom_lab_a04_v1
- kernel_demo.atom_lab_a05_v1
- kernel_demo.atom_lab_a06_v1
- kernel_demo.atom_lab_a07_v1
- kernel_demo.atom_lab_a08_v1
- kernel_demo.atom_lab_a09_v1
- kernel_demo.atom_lab_a10_v1
- kernel_demo.atom_lab_a11_v1
- kernel_demo.composite_analyze_and_clarify_live_smoke_v1
- kernel_demo.composite_analyze_and_clarify_smoke_v1
- kernel_demo.composite_evaluate_match_live_smoke_v1
- kernel_demo.composite_evaluate_match_smoke_v1
- kernel_demo.composite_shape_and_write_live_smoke_v1
- kernel_demo.composite_shape_and_write_smoke_v1
- kernel_demo.detect_questions_smoke_v1
- kernel_demo.handoff_smoke_source_v1
- kernel_demo.handoff_smoke_target_v1
- kernel_demo.multi_step_workflow_smoke_v1
- kernel_demo.quota_exhausted_smoke_v1
- kernel_demo.single_action_compare_and_classify_live_smoke_v1
- kernel_demo.single_action_compare_and_classify_smoke_v1
- kernel_demo.single_action_compose_persuasive_text_live_smoke_v1
- kernel_demo.single_action_compose_persuasive_text_smoke_v1
- kernel_demo.single_action_compose_reply_live_smoke_v1
- kernel_demo.single_action_compose_reply_smoke_v1
- kernel_demo.single_action_detect_issues_live_smoke_v1
- kernel_demo.single_action_detect_issues_smoke_v1
- kernel_demo.single_action_generate_clarifying_questions_live_smoke_v1
- kernel_demo.single_action_generate_clarifying_questions_smoke_v1
- kernel_demo.single_action_generate_gap_rewrites_live_smoke_v1
- kernel_demo.single_action_generate_gap_rewrites_smoke_v1
- kernel_demo.single_action_generate_report_live_smoke_v1
- kernel_demo.single_action_generate_report_smoke_v1
- kernel_demo.single_action_live_smoke_v1
- kernel_demo.single_action_score_match_by_rubric_live_smoke_v1
- kernel_demo.single_action_score_match_by_rubric_smoke_v1
- kernel_demo.single_action_score_multidimensional_axes_live_smoke_v1
- kernel_demo.single_action_score_multidimensional_axes_smoke_v1
- kernel_demo.single_action_smoke_v1
- kernel_demo.single_action_synthesize_angle_live_smoke_v1
- kernel_demo.single_action_synthesize_angle_smoke_v1

## Products

- kernel_demo

## Prompts

- kernel_demo.compare_and_classify.v1
- kernel_demo.compose_persuasive_text.v1
- kernel_demo.compose_reply.v1
- kernel_demo.detect_issues.v1
- kernel_demo.extract_structured_fields.v1
- kernel_demo.generate_clarifying_questions.v1
- kernel_demo.generate_gap_rewrites.v1
- kernel_demo.generate_report.v1
- kernel_demo.language_literal_review.v1
- kernel_demo.score_match_by_rubric.v1
- kernel_demo.score_multidimensional_axes.v1
- kernel_demo.synthesize_angle.v1

## Schemas

- kernel.schemas.compare_classify_input_v1
- kernel.schemas.compare_classify_output_v1
- kernel.schemas.compose_persuasive_text_input_v1
- kernel.schemas.compose_persuasive_text_output_v1
- kernel.schemas.compose_reply_input_v1
- kernel.schemas.compose_reply_output_v1
- kernel.schemas.extract_input_v1
- kernel.schemas.extract_output_v1
- kernel.schemas.generate_document_input_v1
- kernel.schemas.generate_document_output_v1
- kernel.schemas.generate_gap_rewrites_input_v1
- kernel.schemas.generate_gap_rewrites_output_v1
- kernel.schemas.generate_questions_input_v1
- kernel.schemas.generate_questions_output_v1
- kernel.schemas.issue_detection_input_v1
- kernel.schemas.issue_detection_output_v1
- kernel.schemas.language_literal_review_output_v1
- kernel.schemas.score_match_input_v1
- kernel.schemas.score_match_output_v1
- kernel.schemas.score_multidim_input_v1
- kernel.schemas.score_multidim_output_v1
- kernel.schemas.synthesize_angle_input_v1
- kernel.schemas.synthesize_angle_output_v1
- kernel_demo.extract_input_v1
- kernel_demo.extract_output_v1
- kernel_demo.generic_text_input_v1
- kernel_demo.issues_output_v1

## Quotas

- kernel_demo.guest_quota_v1

## Handoffs

- kernel_demo_source_to_target_v1
