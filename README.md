# AnytoolAI Platform

This repository contains the AnytoolAI platform monorepo and its current MVP-A/MVP-B implementation.

The repo is intentionally agent-friendly: short `AGENTS.md`, repo-local docs, executable plans,
validation scripts, architecture tests, config validation, CI, and generated documentation are kept
alongside the implementation.

## Quick start

```bash
python scripts/agent/runner.py doctor
python scripts/agent/runner.py quick-check
python scripts/agent/runner.py frontend-check
python scripts/agent/runner.py full-check
python scripts/agent/runner.py validate-docs
python scripts/agent/runner.py generate-docs --check
```

`python scripts/agent/runner.py <command>` is the canonical cross-platform interface. Use
`python3` where that is the Python 3 executable. `make <target>` recipes are optional thin
aliases over the runner (see `Makefile`); on Windows without native GNU Make, run `make` via
git-bash/WSL or call the runner directly.
The baseline gate includes:

- config validation
- architecture validation
- a DB-free backend pytest subset

It intentionally excludes frontend checks and any test DB provisioning.
The script self-manages `.quick-check-venv` so it does not need to install packages into a system Python.
It always re-execs into `.quick-check-venv`, even if you started from another active virtualenv.
It strips caller-provided `PYTHONPATH`, so no manual `PYTHONPATH` setup is required.
The backend workflow runs on pull requests and pushes to `main`. Windows runs the baseline
directly. Linux runs it inside `full-check`, including documentation validation and the
generated-file check, then runs the frontend suite. Both jobs run `doctor` first.
New PR commits supersede earlier first attempts of the same backend or browser smoke workflow
on that PR. Retries run separately, including their Trivy scans, so retrying an older commit
cannot cancel checks on the latest commit.
These workflows use a separate group per run for pushes to `main`, manual runs and scheduled runs.
The reusable Trivy scan has its own concurrency policy. A later push to `main` can still cancel
an earlier scan for the same workflow and ref.

`atoms-proof` and `live-canary` (see `docs/product-specs/mvp-a-platform-kernel.md`) also require
`.quick-check-venv` and launch their subprocess with its python, not the caller's own interpreter.
Run `quick-check` once first to bootstrap it; otherwise these two commands fail fast with a setup
instruction instead of a raw `No module named 'markdown_it'` error.

Python dependency management uses `uv`, not `pip`. Use `uv add <package>` for runtime dependencies,
`uv add --dev <package>` for dev dependencies, and do not hand-edit `uv.lock`.

Generated docs are written by `generate-docs`. Use `generate-docs --check` in review and CI to
detect drift without changing tracked files.

Use `dev-up`, `dev-status`, and `dev-down` through the runner for a worktree-isolated Compose
environment. The status command prints the derived API and database endpoints. `platform-api`
runs with hot-reload in this dev environment. For the production overlay (`prod-up`/`prod-status`/
`prod-down`) and the full dev/prod split, see `infra/deployment/README.md`.

When blocked, `collect-context` writes a privacy-sanitized JSON bundle under the ignored
`.agent/context/` directory. API and worker runtime logs are structured JSON and use the same
redaction rules.

`full-check` runs the baseline, locked frontend checks (typecheck, unit tests, generated
OpenAPI-contract drift check, build), and the implemented Freelancer suite tests. Kernel and browser
smoke commands will be added only when feature issues deliver real vertical slices.

## Security scanning

`.github/workflows/backend.yml` calls the reusable `.github/workflows/trivy.yml` on pull requests
and pushes to `main`. Trivy also runs weekly on Monday at 03:17 UTC and manually through GitHub
Actions. It scans repository lockfiles, including dev dependencies, and Dockerfile
misconfigurations. Every run saves a `trivy-filesystem-sarif` artifact; non-PR runs also publish
results to GitHub Security under `trivy-filesystem`.

High and Critical dependency vulnerabilities fail the scan and the existing required `full-check`
status. Lower-severity vulnerabilities and Dockerfile misconfigurations stay visible in the report.
No baseline or suppression file is used. To run the same dependency gate locally with Trivy 0.76.1
from a clean checkout:

```bash
trivy fs --scanners vuln --include-dev-deps --severity HIGH,CRITICAL --exit-code 1 .
```

The scan does not build or scan production images; secret scanning and push protection remain
separate. A fresh vulnerability database requires network access.

`.github/dependabot.yml` disables scheduled version-update PRs for Python (`uv`), JavaScript
(`npm`), GitHub Actions, Docker and Docker Compose. Dependabot security updates remain enabled
in GitHub. Dependabot does not auto-merge. A human must assign a real Linear issue.
The same [PR rules](.github/pull_request_template.md) apply to automated and manual PRs.
Use `DEV-<number> - <summary>` or `ANY-<number> - <summary>` and include exactly one full URL
with the same prefix and number in a single visible `## Linear issue` section. Review all affected
manifests/locks and preserve cross-file runtime-version constraints before merging.

SonarQube Cloud analyzes the repository as one public project on the **Free** plan:
[anytoolai-platform](https://sonarcloud.io/project/overview?id=gushinets_anytoolai-platform),
in the `gushinets` organization. Its GitHub App is installed with selected-repository access to
`gushinets/anytoolai-platform`; automatic import of other repositories is disabled.
SonarQube's automatic analysis runs on pushes to `main` and pull requests targeting `main`.
The initial import also analyzes up to five recently active pull requests.

SonarQube reports are advisory. Its native Quality Gate check may report findings, but it is not a
required check in the `protect main` ruleset and does not block merging PRs. No scanner workflow,
`SONAR_TOKEN`, or Quality Gate waiting step is needed for this automatic integration. Automatic
analysis does not import test coverage or external analyzer reports. To add those later, switch
the project to CI-based analysis and disable automatic analysis first; the two methods must not
run together. See [SonarQube automatic analysis](https://docs.sonarsource.com/sonarqube-cloud/analyzing-source-code/automatic-analysis).

The initial scan also reports Python version/test-classification and source-encoding warnings,
and cannot parse `extensions/kernel-demo-ce/tsconfig.json`, which extends a generated `.wxt`
configuration. The report must not be treated as proof of complete analysis coverage; those
warnings need separate follow-up.

## MVPs

- MVP-A1: Atom Runtime Proof — backend proof of all 11 typed atoms individually and in composite workflows, with deterministic and live-provider evidence.
- MVP-A2: Client Surfaces — shared CE-kit, web mirror, consent/paywall/onboarding surfaces, kernel-demo CE, and browser evidence.
- MVP-B: Freelancer Validation Bundle v0 — five web-first Freelancer product bundles added through configs, prompts, schemas, workflows, result renderers, handoff maps, and product events; product Chrome Extensions are optional.

## First places to read

- `AGENTS.md`
- `ARCHITECTURE.md`
- `docs/index.md`
- `docs/product-specs/mvp-scope-source-of-truth.md`
- `docs/core-beliefs.md`
- `docs/agent/harness-engineering-map.md`
- `docs/product-specs/mvp-a-platform-kernel.md`
- `docs/product-specs/mvp-a2-client-surfaces.md`
- `docs/product-specs/mvp-b-freelancer-validation-bundle.md`
