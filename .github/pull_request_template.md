<!--
Required PR title format: DEV-<number> - <summary> or ANY-<number> - <summary>
Example: DEV-1043 - Accept DEV and ANY issue keys in PR metadata
Pattern: ^(?:DEV|ANY)-[1-9][0-9]* - \S.*$

Existing ANY titles remain valid when the issue URL matches.
The same rules apply to automated and manual PRs.
-->

## Linear issue

<!-- Replace the placeholder with one real Linear URL on its own line.
Use URL, <URL> or [label](URL). Match the title's prefix and number. -->

https://linear.app/paveldik/issue/DEV-000/replace-with-real-issue

## Summary

What changed?

## Execution plan

Link: `docs/exec-plans/active/...`

## Scope

In scope:

Out of scope:

## Peer impact

<!-- For integration changes, record the peer SHA inspected, affected contract/map,
and linked peer issue/PR. For an internal change, write None and explain why
the peer is unaffected.

For a joint run, record both tested SHAs, the scenario or command, the result,
and the evidence link. Mark a pair awaiting verification as Pending and list
its intended SHAs and scenario. -->

Run joint verification when the change affects behavior the peer relies on.
Use the [joint runtime verification guide](https://github.com/gushinets/anytoolai-platform/blob/main/docs/integrations/payment-portal.md#joint-runtime-verification)
to choose the pair and scenario.

## Architecture boundaries

- [ ] platform-core does not import product-platforms
- [ ] platform-actions does not import product-platforms
- [ ] extensions contain no prompts
- [ ] provider calls go through Provider Gateway

## Coding conventions

- [ ] new and changed code follows `docs/agent/coding-conventions.md`
- [ ] closed sets stay typed; generated unions are not weakened to `string`
- [ ] boundary parsers reject unknown closed-set values

## Runtime guarantees

- [ ] scenario_session_id preserved where relevant
- [ ] events emitted
- [ ] artifacts saved
- [ ] user-safe errors

## Validation

- [ ] `python scripts/agent/runner.py quick-check`
- [ ] `python scripts/agent/runner.py frontend-check` when frontend code changes
- [ ] `python scripts/agent/runner.py validate-configs`
- [ ] `python scripts/agent/runner.py validate-architecture`
- [ ] real feature-owned smoke evidence when the changed vertical slice supports it

## Follow-up debt

-
