from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests.test_atoms_proof import load_atoms_proof_module
from tests.test_quick_check import load_quick_check_module

if os.name == "nt":
    import msvcrt
else:
    import pwd


@pytest.fixture
def tmp_path(monkeypatch):
    # Exercise real namespace ancestry from a system temp location, not a shared checkout.
    root = (
        load_runner_module(isolate_profile=False)._deployment_user_home()
        / "AppData"
        / "Local"
        / "Temp"
        if os.name == "nt"
        else Path("/tmp")
    )
    with tempfile.TemporaryDirectory(prefix="anytoolai-runner-", dir=root) as directory:
        try:
            yield Path(directory)
        finally:
            # Tests may mock shutil.rmtree/os.open; restore them before cleaning the profile.
            monkeypatch.undo()


@pytest.fixture(autouse=True)
def isolated_deployment_lock_profile(monkeypatch, tmp_path):
    # A synthetic profile must have private ACLs even when pytest runs under a shared CI workspace.
    if os.name == "nt":
        account = os.environ["USERDOMAIN"] + "\\" + os.environ["USERNAME"]
        subprocess.run(
            [
                "icacls.exe",
                str(tmp_path),
                "/inheritance:r",
                "/grant:r",
                f"{account}:(OI)(CI)F",
                "*S-1-5-18:(OI)(CI)F",
                "*S-1-5-32-544:(OI)(CI)F",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    # Lifecycle tests must neither mutate the real operator profile nor share its locks.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))


def load_runner_module(*, isolate_profile=True):
    module_path = Path(__file__).resolve().parents[1] / "scripts" / "agent" / "runner.py"
    spec = importlib.util.spec_from_file_location("runner_module", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if isolate_profile:
        test_home = Path(os.environ["USERPROFILE"] if os.name == "nt" else os.environ["HOME"])
        module._deployment_user_home = lambda: test_home
    return module


def fake_pnpm_list_run(project_paths: list[Path]):
    """Stubs `subprocess.run(["pnpm", "list", "-r", "--depth", "-1", "--json"], ...)`.

    `baseline`'s CI job (where this test module's pytest run actually happens, via
    `quick-check`) has no `pnpm` on PATH -- unlike `full-check` and `client-handoff-smoke`
    -- so `_pnpm_workspace_member_dirs()` must never shell out to a real `pnpm` from a test.
    """

    def run(command, **kwargs):
        assert command == ["pnpm", "list", "-r", "--depth", "-1", "--json"]
        payload = [{"name": path.name, "path": str(path)} for path in project_paths]
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")

    return run


def test_full_check_uses_uv_for_freelancer_suite_install(monkeypatch) -> None:
    runner = load_runner_module()
    quick_check_python = "/tmp/.quick-check-venv/bin/python"
    commands: list[tuple[list[str], dict[str, str] | None]] = []

    checks = []
    monkeypatch.setattr(runner, "quick_check", lambda: checks.append("quick") or 0)
    monkeypatch.setattr(runner, "frontend_check", lambda: checks.append("frontend") or 0)
    monkeypatch.setattr(runner, "quick_check_python", lambda: quick_check_python)
    monkeypatch.setattr(
        runner,
        "build_system_requirements",
        lambda project_root: ["setuptools>=68", "wheel"],
    )
    monkeypatch.setattr(
        runner.shutil, "which", lambda name: "/usr/local/bin/uv" if name == "uv" else None
    )
    monkeypatch.setattr(
        runner,
        "baseline_env",
        lambda: {
            "TMPDIR": "/tmp/quick-check",
            "TMP": "/tmp/quick-check",
            "TEMP": "/tmp/quick-check",
        },
    )
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: commands.append((list(command), dict(env))) or 0,
    )

    exit_code = runner.full_check()

    assert exit_code == 0
    assert checks == ["quick", "frontend"]
    assert commands[0][0] == [
        "/usr/local/bin/uv",
        "pip",
        "install",
        "--config-file",
        str(runner.ROOT / "infra" / "python" / "uv-build.toml"),
        "--python",
        quick_check_python,
        "setuptools>=68",
        "wheel",
        "setuptools==82.0.1",
        "wheel==0.46.3",
        "packaging==26.2",
    ]
    assert "PYTHONPATH" not in commands[0][1]
    assert commands[1][0] == [
        "/usr/local/bin/uv",
        "pip",
        "install",
        "--config-file",
        str(runner.ROOT / "infra" / "python" / "uv-build.toml"),
        "--python",
        quick_check_python,
        "--no-build-isolation",
        "--no-deps",
        "-e",
        str(runner.FREELANCER_SUITE_ROOT),
    ]
    assert "PYTHONPATH" not in commands[1][1]
    assert commands[2][0] == [
        quick_check_python,
        "-m",
        "pytest",
        "packages/backend/product-platforms/freelancer-suite/tests",
        "tests/test_quick_check.py",
    ]
    assert "PYTHONPATH" not in commands[2][1]


def test_build_system_requirements_reads_declared_build_dependencies(tmp_path) -> None:
    runner = load_runner_module()
    project_root = tmp_path / "freelancer-suite"
    project_root.mkdir()
    (project_root / "pyproject.toml").write_text(
        "\n".join(
            [
                "[build-system]",
                'requires = ["setuptools>=68", "wheel"]',
                'build-backend = "setuptools.build_meta"',
            ]
        ),
        encoding="utf-8",
    )

    requirements = runner.build_system_requirements(project_root)

    assert requirements == ["setuptools>=68", "wheel"]


def test_runner_env_uses_workspace_owned_temp_and_cache_dirs(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    repo_root = tmp_path / "repo"
    tmp_root = repo_root / ".quick-check-tmp"

    monkeypatch.setattr(runner, "ROOT", repo_root)
    monkeypatch.setattr(runner, "TMP_ROOT", tmp_root)
    monkeypatch.setenv("PYTHONPATH", "/existing/path")

    env = runner.runner_env()

    assert env["TMPDIR"] == str(tmp_root / "tmp")
    assert env["TMP"] == str(tmp_root / "tmp")
    assert env["TEMP"] == str(tmp_root / "tmp")
    assert env["UV_CACHE_DIR"] == str(tmp_root / "uv-cache")
    assert env["PIP_CACHE_DIR"] == str(tmp_root / "pip-cache")
    assert env["PYTEST_DEBUG_TEMPROOT"] == str(tmp_root / "pytest")
    assert str(repo_root / "packages" / "backend" / "platform-core" / "src") in env["PYTHONPATH"]
    assert "/existing/path" in env["PYTHONPATH"]


def test_doctor_requires_uv(monkeypatch) -> None:
    runner = load_runner_module()

    monkeypatch.setattr(runner.sys, "version_info", (3, 12, 1))
    monkeypatch.setattr(runner.importlib.util, "find_spec", lambda module: object())
    monkeypatch.setattr(
        runner.shutil,
        "which",
        lambda name: None if name == "uv" else f"/usr/local/bin/{name}",
    )

    exit_code = runner.doctor()

    assert exit_code == 1


def test_doctor_optional_tools_excludes_just(monkeypatch, capsys) -> None:
    runner = load_runner_module()

    # node/npm are required, not optional, as of round 45: tests/architecture (part of every
    # quick-check run) shells out to scripts/agent/js_scope_resolver.mjs for real JS/TS parsing.
    assert runner.REQUIRED_TOOLS == ["uv", "node", "npm"]
    assert runner.OPTIONAL_TOOLS == ["pnpm", "docker"]

    probed: list[str] = []

    def fake_probe_tool(name: str) -> tuple[bool, str]:
        probed.append(name)
        return True, f"/usr/local/bin/{name}"

    monkeypatch.setattr(runner.sys, "version_info", (3, 12, 1))
    monkeypatch.setattr(runner.importlib.util, "find_spec", lambda module: object())
    monkeypatch.setattr(runner, "probe_tool", fake_probe_tool)

    exit_code = runner.doctor()

    assert exit_code == 0
    assert "just" not in probed
    assert probed == ["uv", "node", "npm", "pnpm", "docker"]

    output = capsys.readouterr().out
    assert "Required tool node: /usr/local/bin/node" in output
    assert "Required tool npm: /usr/local/bin/npm" in output
    assert "Optional tool pnpm: ok" in output
    assert "Optional tool docker: ok" in output
    assert "just" not in output


def test_frontend_check_uses_frozen_install_and_real_checks(monkeypatch) -> None:
    runner = load_runner_module()
    commands: list[list[str]] = []
    monkeypatch.setattr(
        runner,
        "run",
        lambda command: commands.append(list(command)) or 0,
    )
    monkeypatch.setattr(runner.subprocess, "run", fake_pnpm_list_run([]))

    assert runner.frontend_check() == 0
    assert commands == [
        ["pnpm", "install", "--frozen-lockfile"],
        ["pnpm", "-r", "lint"],
        ["pnpm", "-r", "typecheck"],
        ["pnpm", "-r", "test"],
        ["pnpm", "-r", "--if-present", "generate-api-types:check"],
        ["pnpm", "-r", "build"],
    ]


def test_frontend_check_fails_when_a_workspace_has_no_lint_script(
    monkeypatch, tmp_path, capsys
) -> None:
    runner = load_runner_module()
    repo_root = tmp_path / "repo"
    linted = repo_root / "packages" / "frontend" / "linted"
    unlinted = repo_root / "packages" / "frontend" / "unlinted"
    repo_root.mkdir(parents=True)
    linted.mkdir(parents=True)
    unlinted.mkdir(parents=True)
    (repo_root / "package.json").write_text('{"name": "root"}', encoding="utf-8")
    (linted / "package.json").write_text(
        '{"name": "linted", "scripts": {"lint": "eslint ."}}', encoding="utf-8"
    )
    (unlinted / "package.json").write_text(
        '{"name": "unlinted", "scripts": {"typecheck": "tsc --noEmit"}}', encoding="utf-8"
    )
    monkeypatch.setattr(runner, "ROOT", repo_root)
    monkeypatch.setattr(runner.subprocess, "run", fake_pnpm_list_run([repo_root, linted, unlinted]))
    commands: list[list[str]] = []
    monkeypatch.setattr(runner, "run", lambda command: commands.append(list(command)) or 0)

    exit_code = runner.frontend_check()

    assert exit_code != 0
    # Never even reaches `pnpm install` -- the missing-lint workspace is caught up front.
    assert commands == []
    # The workspace root itself (present in `pnpm list`'s own output) must not be treated as a
    # maintained frontend workspace that needs `scripts.lint`.
    assert "packages/frontend/unlinted" in capsys.readouterr().err


def test_pnpm_workspace_member_dirs_asks_pnpm_and_excludes_root(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    repo_root = tmp_path / "repo"
    member = repo_root / "packages" / "frontend" / "ce-kit"
    monkeypatch.setattr(runner, "ROOT", repo_root)
    monkeypatch.setattr(runner.subprocess, "run", fake_pnpm_list_run([repo_root, member]))

    assert runner._pnpm_workspace_member_dirs() == [member]


def test_pnpm_workspace_member_dirs_bounds_subprocess_with_timeout_and_closed_stdin(
    monkeypatch, tmp_path
) -> None:
    runner = load_runner_module()
    repo_root = tmp_path / "repo"
    calls: list[tuple[list[str], dict]] = []

    def fake_run(command, **kwargs):
        calls.append((list(command), kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="[]", stderr="")

    monkeypatch.setattr(runner, "ROOT", repo_root)
    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    runner._pnpm_workspace_member_dirs()

    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command == ["pnpm", "list", "-r", "--depth", "-1", "--json"]
    assert kwargs["cwd"] == repo_root
    assert kwargs["check"] is True
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["timeout"] == runner.PNPM_WORKSPACE_LIST_TIMEOUT_SECONDS


def test_pnpm_workspace_member_dirs_returns_none_when_pnpm_is_missing(monkeypatch, capsys) -> None:
    runner = load_runner_module()

    def fake_run(command, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "pnpm")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    assert runner._pnpm_workspace_member_dirs() is None
    assert "pnpm" in capsys.readouterr().err


def test_pnpm_workspace_member_dirs_returns_none_when_pnpm_fails(monkeypatch, capsys) -> None:
    runner = load_runner_module()

    def fake_run(command, **kwargs):
        raise subprocess.CalledProcessError(returncode=1, cmd=command, stderr="boom")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    assert runner._pnpm_workspace_member_dirs() is None
    err = capsys.readouterr().err
    assert "exit 1" in err
    assert "boom" in err


def test_pnpm_workspace_member_dirs_returns_none_when_pnpm_times_out(monkeypatch, capsys) -> None:
    runner = load_runner_module()

    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(cmd=command, timeout=kwargs.get("timeout"))

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    assert runner._pnpm_workspace_member_dirs() is None
    assert "timed out" in capsys.readouterr().err


def test_frontend_check_fails_when_pnpm_workspace_discovery_fails(monkeypatch) -> None:
    runner = load_runner_module()

    def fake_run(command, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "pnpm")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    commands: list[list[str]] = []
    monkeypatch.setattr(runner, "run", lambda command: commands.append(list(command)) or 0)

    assert runner.frontend_check() != 0
    # Never even reaches `pnpm install` -- discovery failure is caught up front, not left to
    # crash the whole check with an unhandled traceback.
    assert commands == []


def test_run_sequence_stops_and_propagates_on_first_failure(monkeypatch) -> None:
    runner = load_runner_module()
    commands: list[list[str]] = []

    def fake_run(command: list[str]) -> int:
        commands.append(list(command))
        return 1 if command == ["pnpm", "-r", "lint"] else 0

    monkeypatch.setattr(runner, "run", fake_run)
    monkeypatch.setattr(runner.subprocess, "run", fake_pnpm_list_run([]))

    assert runner.frontend_check() == 1
    assert commands == [
        ["pnpm", "install", "--frozen-lockfile"],
        ["pnpm", "-r", "lint"],
    ]


def test_quick_check_strips_pythonpath_from_subprocess_env(monkeypatch) -> None:
    runner = load_runner_module()
    recorded: dict[str, str] = {}

    monkeypatch.setenv("PYTHONPATH", "/some/path")
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: recorded.update(env) or 0,
    )

    exit_code = runner.quick_check()

    assert exit_code == 0
    assert "PYTHONPATH" not in recorded


def test_quick_check_bootstrap_only_appends_flag_to_subprocess_command(monkeypatch) -> None:
    runner = load_runner_module()
    commands: list[list[str]] = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: commands.append(list(command)) or 0
    )

    assert runner.quick_check(bootstrap_only=True) == 0

    assert commands == [[runner.sys.executable, "scripts/agent/quick_check.py", "--bootstrap-only"]]


def test_main_forwards_bootstrap_only_to_quick_check(monkeypatch) -> None:
    """ANY-390: `runner.py quick-check --bootstrap-only` must work through the canonical
    `python scripts/agent/runner.py <command>` interface (AGENTS.md) -- live-canary.yml relies on
    this, not on calling quick_check.py directly."""
    runner = load_runner_module()
    calls: list[bool] = []
    monkeypatch.setattr(
        runner, "quick_check", lambda *, bootstrap_only=False: calls.append(bootstrap_only) or 0
    )

    assert runner.main(["quick-check", "--bootstrap-only"]) == 0

    assert calls == [True]


def test_main_rejects_bootstrap_only_for_other_commands(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner, "doctor", lambda: pytest.fail("doctor must not run for a rejected flag combination")
    )

    assert runner.main(["doctor", "--bootstrap-only"]) == 2

    assert "--bootstrap-only is only valid with quick-check" in capsys.readouterr().err


def test_postgresql_check_uses_marker_driven_backend_roots(monkeypatch) -> None:
    runner = load_runner_module()
    commands: list[list[str]] = []
    tmp_root = Path("/tmp/repo/.quick-check-tmp")
    monkeypatch.setenv(
        runner.POSTGRESQL_TEST_DATABASE_URL_ENV,
        "postgresql+psycopg://anytoolai:anytoolai@127.0.0.1:5432/postgres",
    )
    monkeypatch.setattr(runner.sys, "executable", "/tmp/repo/.venv/bin/python")
    monkeypatch.setattr(runner.os, "getpid", lambda: 1234)
    monkeypatch.setattr(runner, "TMP_ROOT", tmp_root)
    monkeypatch.setattr(runner, "PYTEST_BASETEMP_ROOT", tmp_root / "pytest-runs")
    monkeypatch.setattr(
        runner,
        "run",
        lambda command: commands.append(list(command)) or 0,
    )

    assert runner.postgresql_check() == 0
    assert commands == [
        [
            "/tmp/repo/.venv/bin/python",
            "-m",
            "pytest",
            "-m",
            "postgresql",
            "--basetemp",
            str(tmp_root / "pytest-runs" / "postgresql-1234"),
            "packages/backend/platform-core/tests",
            "packages/backend/platform-actions/tests",
            "apps/platform-api/tests",
            "apps/platform-worker/tests",
            "-q",
        ]
    ]


def test_postgresql_check_fails_without_maintenance_database_url(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.delenv(runner.POSTGRESQL_TEST_DATABASE_URL_ENV, raising=False)
    monkeypatch.setattr(
        runner,
        "run",
        lambda command: pytest.fail(f"pytest must not run without the database URL: {command}"),
    )

    assert runner.postgresql_check() == 2
    assert runner.POSTGRESQL_TEST_DATABASE_URL_ENV in capsys.readouterr().err


def test_backend_keeps_both_platforms_and_runs_the_linux_baseline_once() -> None:
    directory = Path(__file__).resolve().parents[1] / ".github/workflows"
    jobs = yaml.safe_load((directory / "backend.yml").read_text(encoding="utf-8"))["jobs"]
    windows = jobs["baseline"]
    assert windows["name"] == "baseline (windows-latest)"
    assert windows["runs-on"] == "windows-latest"
    assert jobs["full-check"]["runs-on"] == "ubuntu-latest"
    all_commands = "\n".join(
        step["run"] for job in jobs.values() for step in job.get("steps", []) if "run" in step
    )
    prefix = "uv run --no-sync python scripts/agent/runner.py "
    for job, check in ((windows, "quick-check"), (jobs["full-check"], "full-check")):
        commands = [step["run"] for step in job["steps"] if "run" in step]
        assert commands.index(prefix + "doctor") < commands.index(prefix + check)
        assert all_commands.count("scripts/agent/runner.py " + check) == 1
    assert not (directory / "frontend.yml").exists()
    assert not (directory / "docs.yml").exists()


def test_full_check_fails_if_the_reusable_trivy_scan_does_not_succeed() -> None:
    path = Path(__file__).resolve().parents[1] / ".github/workflows/backend.yml"
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    assert jobs["trivy"]["uses"] == "./.github/workflows/trivy.yml"
    full_check = jobs["full-check"]
    assert full_check["needs"] == "trivy"
    assert full_check["if"] == "${{ !cancelled() }}"
    assert not full_check.get("continue-on-error")
    assert any(
        step.get("if") == "${{ needs.trivy.result != 'success' }}"
        and step.get("run") == "exit 1"
        and not step.get("continue-on-error")
        for step in full_check["steps"]
    )


@pytest.mark.parametrize(
    "filename", ["backend.yml", "product-smoke.yml", "client-handoff-smoke.yml"]
)
def test_ci_groups_only_first_attempts_of_the_same_workflow_and_pr(filename) -> None:
    path = Path(__file__).resolve().parents[1] / ".github/workflows" / filename
    policy = yaml.safe_load(path.read_text(encoding="utf-8"))["concurrency"]
    assert policy["group"] == (
        "${{ github.workflow }}-${{ github.event_name == 'pull_request' && "
        "github.run_attempt == '1' && github.ref || github.run_id }}"
    )
    assert policy["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_trivy_leaves_pr_cancellation_to_the_caller_and_groups_other_scans_by_ref() -> None:
    path = Path(__file__).resolve().parents[1] / ".github/workflows/trivy.yml"
    policy = yaml.safe_load(path.read_text(encoding="utf-8"))["concurrency"]
    assert policy["group"] == (
        "trivy-${{ github.workflow }}-${{ github.event_name == 'pull_request' && "
        "github.run_id || github.ref }}"
    )
    assert policy["cancel-in-progress"] is True


def test_required_backend_workflow_runs_canonical_postgresql_check() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load(
        (repo_root / ".github" / "workflows" / "backend.yml").read_text(encoding="utf-8")
    )
    triggers = workflow.get("on", workflow.get(True))
    assert "pull_request" in triggers

    job = workflow["jobs"]["postgresql-quota-concurrency"]
    assert job.get("continue-on-error") is not True
    steps_by_name = {step.get("name"): step for step in job["steps"]}
    postgresql_step = steps_by_name["Run all PostgreSQL production-semantics tests"]
    assert postgresql_step["run"] == (
        "uv run --no-sync python scripts/agent/runner.py postgresql-check"
    )
    assert postgresql_step["env"]["ANYTOOLAI_POSTGRES_TEST_DATABASE_URL"] == (
        "postgresql+psycopg://anytoolai:anytoolai@127.0.0.1:5432/postgres"
    )


def test_compose_smoke_prod_checks_ports_then_boots_before_smoke_and_always_tears_down() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load(
        (repo_root / ".github/workflows/backend.yml").read_text(encoding="utf-8")
    )
    job = workflow["jobs"]["compose-smoke-prod"]
    # ANY-950: the real boot and kernel_demo smoke run on operator-selected, non-default ports
    # shared by every step through the job environment.
    assert job["env"] == {
        "ANYTOOLAI_PROD_API_PORT": "18750",
        "ANYTOOLAI_PROD_WEB_PORT": "13750",
    }
    steps = job["steps"]
    run_steps = [step for step in steps if "run" in step]
    prefix = "uv run --no-sync python scripts/agent/runner.py "
    assert [step["run"] for step in run_steps] == [
        "uv sync --locked --group dev --config-file infra/python/uv-build.toml",
        "uv run --no-sync --no-build python -m pytest tests/compose",
        prefix + "prod-fake-up",
        prefix + "prod-smoke",
        prefix + "prod-fake-down",
    ]
    boot, teardown = run_steps[2], run_steps[-1]
    assert "if" not in boot
    assert teardown["if"] == "always()"
    assert boot["env"] == teardown["env"]
    assert boot["env"]["ANYTOOLAI_ENABLED_PRODUCT_IDS"] == "kernel_demo"
    for key in ("ANYTOOLAI_POSTGRES_USER", "ANYTOOLAI_POSTGRES_PASSWORD", "ANYTOOLAI_POSTGRES_DB"):
        assert boot["env"][key]
    assert "env" not in run_steps[1]


def _compose_stack_check_action() -> dict:
    repo_root = Path(__file__).resolve().parents[1]
    return yaml.safe_load(
        (repo_root / ".github" / "actions" / "compose-stack-check" / "action.yml").read_text(
            encoding="utf-8"
        )
    )


def test_compose_stack_check_action_scopes_secrets_to_exactly_two_steps() -> None:
    """ANY-391 code review round 2: the boot/run/log-dump/teardown/upload sequence used to be
    duplicated verbatim across compose-smoke-dev, live-canary, and atoms-proof -- extracted into
    this composite action. The original `code-review` finding (secrets scoped to exactly the
    dev-up and check-command steps, not job-level, not every other step) now lives here instead of
    in live-canary.yml directly, so it must still hold at the action level."""
    action = _compose_stack_check_action()
    assert action["runs"]["using"] == "composite"
    steps = action["runs"]["steps"]

    secret_needing_runs = {
        "uv run --no-sync python scripts/agent/runner.py dev-up",
        "uv run --no-sync python scripts/agent/runner.py ${{ inputs.check-command }}",
    }
    for step in steps:
        step_env = step.get("env", {})
        if step.get("run") in secret_needing_runs:
            assert step_env.get("OPENAI_API_KEY") == "${{ inputs.openai-api-key }}", step
            assert (
                step_env.get("ANYTOOLAI_LIVE_CANARY_TOKEN") == "${{ inputs.live-canary-token }}"
            ), step
        else:
            assert "OPENAI_API_KEY" not in step_env, step
            assert "ANYTOOLAI_LIVE_CANARY_TOKEN" not in step_env, step


def test_compose_stack_check_action_shape() -> None:
    """Structural contract: bootstrap is conditional on the input, teardown always runs, the
    evidence upload is conditional and always runs when enabled, and failure log-dump only runs on
    failure. A drift in any of these silently breaks every one of the three call sites."""
    action = _compose_stack_check_action()
    steps = action["runs"]["steps"]
    steps_by_run = {step.get("run"): step for step in steps if step.get("run")}

    bootstrap_step = steps_by_run[
        "uv run --no-sync python scripts/agent/runner.py quick-check --bootstrap-only"
    ]
    assert bootstrap_step["if"] == "inputs.bootstrap-quick-check == 'true'"

    dump_step = next(s for s in steps if s.get("name") == "Dump Docker Compose logs on failure")
    assert dump_step["if"] == "failure()"

    teardown_step = steps_by_run["uv run --no-sync python scripts/agent/runner.py dev-down"]
    assert teardown_step["name"] == "Tear down dev stack"
    assert teardown_step["if"] == "always()"

    upload_step = next(s for s in steps if s.get("name") == "Upload evidence report")
    assert upload_step["if"] == "always() && inputs.upload-evidence == 'true'"
    assert upload_step["with"]["name"] == "${{ inputs.evidence-artifact-name }}"
    assert upload_step["with"]["path"] == "${{ inputs.evidence-artifact-path }}"
    assert upload_step["with"]["if-no-files-found"] == "error"

    assert action["inputs"]["bootstrap-quick-check"]["default"] == "false"
    assert action["inputs"]["upload-evidence"]["default"] == "false"
    assert action["inputs"]["openai-api-key"]["default"] == ""
    assert action["inputs"]["live-canary-token"]["default"] == ""


def test_compose_smoke_dev_workflow_delegates_to_compose_stack_check_once() -> None:
    """Regression: a merge with main once unioned this job's clean composite-action step with a
    pre-refactor manual dev-up/check/teardown block instead of picking one side, so the job ran
    the whole boot/check/teardown lifecycle twice per run and passed a stray `version` key the
    composite action never declares (only `uv-version`, defaulted from the action itself)."""
    repo_root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load(
        (repo_root / ".github" / "workflows" / "backend.yml").read_text(encoding="utf-8")
    )

    job = workflow["jobs"]["compose-smoke-dev"]

    # A local action reference (./.github/actions/...) can only be resolved after the repo is
    # checked out, so a job-level checkout step must come first, before the composite-action call.
    assert len(job["steps"]) == 2
    checkout_step, step = job["steps"]
    assert checkout_step["uses"].startswith("actions/checkout@")
    assert step["uses"] == "./.github/actions/compose-stack-check"
    assert step["with"]["check-command"] == "dev-smoke"
    assert "version" not in step["with"]


def test_live_canary_workflow_delegates_to_compose_stack_check_with_secrets() -> None:
    """`code-review` finding (round 1, preserved through the round-2 composite-action extraction):
    OPENAI_API_KEY/ANYTOOLAI_LIVE_CANARY_TOKEN must not sit at job level (every step would inherit
    them for no reason) and must reach the composite action so its dev-up/check-command steps get
    them -- runner.py's live-canary command reads both directly from its own process env for its
    LIVE000/LIVE011 fail-fast checks, and docker-compose.yml's worker/platform-api services
    interpolate them at container-creation time during dev-up."""
    repo_root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load(
        (repo_root / ".github" / "workflows" / "live-canary.yml").read_text(encoding="utf-8")
    )

    job = workflow["jobs"]["live-canary"]
    assert "OPENAI_API_KEY" not in job.get("env", {})
    assert "ANYTOOLAI_LIVE_CANARY_TOKEN" not in job.get("env", {})
    assert job.get("timeout-minutes") == 30

    # A local action reference (./.github/actions/...) can only be resolved after the repo is
    # checked out, so a job-level checkout step must come first, before the composite-action call.
    assert len(job["steps"]) == 2
    checkout_step, step = job["steps"]
    assert checkout_step["uses"].startswith("actions/checkout@")
    assert step["uses"] == "./.github/actions/compose-stack-check"
    assert step["with"]["bootstrap-quick-check"] == "true"
    assert step["with"]["check-command"] == "live-canary"
    assert step["with"]["openai-api-key"] == "${{ secrets.OPENAI_API_KEY }}"
    assert step["with"]["live-canary-token"] == "${{ secrets.ANYTOOLAI_LIVE_CANARY_TOKEN }}"
    assert step["with"]["upload-evidence"] == "true"
    assert step["with"]["evidence-artifact-path"] == ".agent/live-canary/"


def test_required_backend_workflow_runs_atoms_proof() -> None:
    """ANY-391: atoms-proof must run in CI on every PR/push to main. Without this test, the
    `atoms-proof` job could silently disappear from backend.yml, lose its required managed-`uv`
    bootstrap, or lose its always()-teardown (inherited from the composite action, but the job
    must still wire it up with the right inputs), and nothing else in the suite would catch it."""
    repo_root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load(
        (repo_root / ".github" / "workflows" / "backend.yml").read_text(encoding="utf-8")
    )
    triggers = workflow.get("on", workflow.get(True))
    assert "pull_request" in triggers
    assert "main" in triggers["push"]["branches"]

    job = workflow["jobs"]["atoms-proof"]
    assert job.get("continue-on-error") is not True
    assert job.get("timeout-minutes") == 30

    # A local action reference (./.github/actions/...) can only be resolved after the repo is
    # checked out, so a job-level checkout step must come first, before the composite-action call.
    assert len(job["steps"]) == 2
    checkout_step, step = job["steps"]
    assert checkout_step["uses"].startswith("actions/checkout@")
    assert step["uses"] == "./.github/actions/compose-stack-check"
    assert step["with"]["bootstrap-quick-check"] == "true"
    assert step["with"]["check-command"] == "atoms-proof"
    assert step["with"]["upload-evidence"] == "true"
    assert step["with"]["evidence-artifact-name"] == "atoms-proof-evidence"
    assert step["with"]["evidence-artifact-path"] == ".agent/atoms-proof/"


def test_resolve_postgres_db_falls_back_to_dev_default(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_POSTGRES_DB", raising=False)

    assert runner.resolve_postgres_db() == "anytoolai"

    monkeypatch.setenv("ANYTOOLAI_POSTGRES_DB", "myproject")

    assert runner.resolve_postgres_db() == "myproject"


def test_runtime_identity_is_stable_and_worktree_specific(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_API_PORT", raising=False)
    monkeypatch.delenv("ANYTOOLAI_POSTGRES_PORT", raising=False)

    first = runner.runtime_identity(tmp_path / "worktree-a")
    repeated = runner.runtime_identity(tmp_path / "worktree-a")
    second = runner.runtime_identity(tmp_path / "worktree-b")

    assert first == repeated
    assert first.compose_project.startswith("anytoolai-")
    assert first.compose_project != second.compose_project
    assert (first.api_port, first.postgres_port) != (second.api_port, second.postgres_port)


def test_runtime_identity_supports_explicit_port_overrides(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    monkeypatch.setenv("ANYTOOLAI_API_PORT", "18123")
    monkeypatch.setenv("ANYTOOLAI_POSTGRES_PORT", "15555")

    identity = runner.runtime_identity(tmp_path)

    assert identity.api_port == 18123
    assert identity.postgres_port == 15555


def test_check_ports_available_mentions_cli_flag_when_given(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(runner, "port_available", lambda port: False)

    result = runner._check_ports_available(
        "DEV002", [("API", 18123, "ANYTOOLAI_API_PORT", "--api-port")]
    )

    stderr = capsys.readouterr().err
    assert result is False
    assert "DEV002: API port 18123 is occupied." in stderr
    assert "ANYTOOLAI_API_PORT" in stderr
    assert "--api-port" in stderr


def test_check_ports_available_omits_cli_flag_when_none(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(runner, "port_available", lambda port: False)

    result = runner._check_ports_available(
        "PROD002", [("PostgreSQL", 5432, "ANYTOOLAI_POSTGRES_PORT", None)]
    )

    assert result is False
    stderr = capsys.readouterr().err
    assert (
        "PROD002: PostgreSQL port 5432 is occupied. Override with ANYTOOLAI_POSTGRES_PORT."
        == stderr.strip()
    )
    assert "--postgres-port" not in stderr


def test_check_ports_available_uses_the_variable_name_given_by_the_caller(
    monkeypatch, capsys
) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(runner, "port_available", lambda port: False)

    runner._check_ports_available("PROD002", [("API", 8000, "ANYTOOLAI_PROD_API_PORT", None)])

    stderr = capsys.readouterr().err
    assert "Override with ANYTOOLAI_PROD_API_PORT." in stderr
    assert "ANYTOOLAI_API_PORT." not in stderr


def test_check_ports_available_uses_the_cli_flag_given_by_the_caller(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(runner, "port_available", lambda port: False)

    runner._check_ports_available(
        "DEV002", [("Redis", 6379, "ANYTOOLAI_REDIS_PORT", "--redis-port")]
    )

    stderr = capsys.readouterr().err
    assert "--redis-port" in stderr


def test_check_ports_available_returns_true_when_all_free(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(runner, "port_available", lambda port: True)

    assert (
        runner._check_ports_available(
            "DEV002",
            [
                ("API", 18123, "ANYTOOLAI_API_PORT", "--api-port"),
                ("PostgreSQL", 15555, "ANYTOOLAI_POSTGRES_PORT", "--postgres-port"),
            ],
        )
        is True
    )


def test_dev_up_fails_before_compose_when_port_is_occupied(monkeypatch) -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "port_available", lambda port: port != identity.api_port)
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: (_ for _ in ()).throw(AssertionError("compose must not run")),
    )

    assert runner.dev_up() == 1


def test_dev_ready_waits_for_health(monkeypatch) -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner.urllib.request, "urlopen", lambda url, timeout: Response())

    assert runner.dev_ready() == 0


class _FakeProcess:
    def __init__(self, pid=4321, wait_effects=None):
        self.pid = pid
        self._wait_effects = list(wait_effects or [])
        self.wait_calls: list[float | None] = []

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        effect = self._wait_effects.pop(0) if self._wait_effects else None
        if isinstance(effect, Exception):
            raise effect
        return effect


# _terminate_process_group() is POSIX-only (os.getpgid()/os.killpg() don't exist on Windows at
# all, matching client_handoff_smoke()'s own Popen(start_new_session=True) and the
# client-handoff-smoke CI job itself, which only runs on ubuntu-latest) -- monkeypatch.setattr()
# on a nonexistent Windows os attribute fails with AttributeError before the test body even runs.
_posix_only = pytest.mark.skipif(
    sys.platform == "win32",
    reason="_terminate_process_group() uses POSIX-only os.getpgid()/os.killpg()",
)


@_posix_only
def test_terminate_process_group_ignores_a_group_that_exits_between_getpgid_and_sigterm(
    monkeypatch,
) -> None:
    # Race: the process group can exit on its own right after getpgid() succeeds but before
    # killpg() runs. This is called from a `finally` cleanup block, so an uncaught
    # ProcessLookupError here would replace -- and mask -- whatever result was about to be
    # returned, rather than just being a harmless no-op cleanup.
    runner = load_runner_module()
    process = _FakeProcess()
    monkeypatch.setattr(runner.os, "getpgid", lambda pid: 999)

    def _killpg(pgid, sig):
        raise ProcessLookupError()

    monkeypatch.setattr(runner.os, "killpg", _killpg)

    runner._terminate_process_group(process)  # must not raise

    assert process.wait_calls == []


@_posix_only
def test_terminate_process_group_escalates_to_sigkill_and_reaps_it(monkeypatch) -> None:
    runner = load_runner_module()
    process = _FakeProcess(
        wait_effects=[runner.subprocess.TimeoutExpired(cmd="x", timeout=10), None]
    )
    killpg_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(runner.os, "getpgid", lambda pid: 999)
    monkeypatch.setattr(runner.os, "killpg", lambda pgid, sig: killpg_calls.append((pgid, sig)))

    runner._terminate_process_group(process)

    assert killpg_calls == [(999, runner.signal.SIGTERM), (999, runner.signal.SIGKILL)]
    # Reaped after SIGKILL, not just after the first (timed-out) wait.
    assert process.wait_calls == [10, None]


@_posix_only
def test_terminate_process_group_ignores_a_group_that_exits_between_timeout_and_sigkill(
    monkeypatch,
) -> None:
    runner = load_runner_module()
    process = _FakeProcess(wait_effects=[runner.subprocess.TimeoutExpired(cmd="x", timeout=10)])
    monkeypatch.setattr(runner.os, "getpgid", lambda pid: 999)

    def _killpg(pgid, sig):
        if sig == runner.signal.SIGKILL:
            raise ProcessLookupError()

    monkeypatch.setattr(runner.os, "killpg", _killpg)

    runner._terminate_process_group(process)  # must not raise


def test_dev_status_and_down_are_scoped_to_worktree_project(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    commands: list[list[str]] = []
    timeouts: list[float | None] = []
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: tmp_path / "profile")
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, timeout=None: (
            commands.append(list(command)) or timeouts.append(timeout) or 0
        ),
    )

    assert runner.dev_status() == 0
    assert runner.dev_down() == 0
    assert all(identity.compose_project in command for command in commands)
    assert commands[0][-1] == "ps"
    assert commands[1][-2:] == ["down", "--remove-orphans"]
    assert timeouts == [
        runner.COMPOSE_QUERY_TIMEOUT_SECONDS,
        runner.COMPOSE_TEARDOWN_TIMEOUT_SECONDS,
    ]


def test_compose_command_passes_base_and_override_files_explicitly(monkeypatch) -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)

    command = runner._compose_command(identity, "ps")

    assert command == [
        "docker",
        "compose",
        "--project-name",
        "anytoolai-12345678",
        "-f",
        str(runner.COMPOSE_FILE),
        "-f",
        str(runner.COMPOSE_OVERRIDE_FILE),
        "ps",
    ]


def test_database_url_is_a_usable_connection_string(monkeypatch) -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setenv("ANYTOOLAI_POSTGRES_USER", "devuser")
    monkeypatch.setenv("ANYTOOLAI_POSTGRES_PASSWORD", "devpassword")
    monkeypatch.setenv("ANYTOOLAI_POSTGRES_DB", "devdb")

    url = identity.database_url

    assert url == "postgresql://devuser:devpassword@127.0.0.1:15555/devdb"


def test_database_url_falls_back_to_dev_defaults(monkeypatch) -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.delenv("ANYTOOLAI_POSTGRES_USER", raising=False)
    monkeypatch.delenv("ANYTOOLAI_POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("ANYTOOLAI_POSTGRES_DB", raising=False)

    assert identity.database_url == "postgresql://anytoolai:anytoolai@127.0.0.1:15555/anytoolai"


def test_database_url_percent_encodes_reserved_characters_in_credentials(monkeypatch) -> None:
    """Team-lead review finding: a password containing a reserved URL character (@, :, /, %, #)
    must not silently parse into the wrong host/user -- see storage/db.py's
    build_postgres_url_from_env for the same fix applied to the app's own internal DSN."""
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setenv("ANYTOOLAI_POSTGRES_USER", "devuser")
    monkeypatch.setenv("ANYTOOLAI_POSTGRES_PASSWORD", "p@ss:w/rd%20#1")
    monkeypatch.setenv("ANYTOOLAI_POSTGRES_DB", "devdb")

    url = identity.database_url

    # urlsplit() doesn't unquote netloc components -- confirm the raw URL parses into the right
    # host/user/db (proving the reserved chars didn't corrupt netloc parsing), then unquote the
    # password back to its original value to confirm nothing was lost or mangled.
    parsed = urllib.parse.urlsplit(url)
    assert parsed.hostname == "127.0.0.1"
    assert parsed.port == 15555
    assert parsed.username == "devuser"
    assert urllib.parse.unquote(parsed.password) == "p@ss:w/rd%20#1"
    assert parsed.path == "/devdb"


def test_database_url_survives_the_real_sqlalchemy_consumer_path_for_reserved_db_name_chars(
    monkeypatch,
) -> None:
    """Seventeenth code review pass finding: an un-encoded reserved character in the db name
    (e.g. "?") is parsed by sqlalchemy's make_url() as the start of a query string, not part of
    the path -- letting ANYTOOLAI_POSTGRES_DB inject arbitrary extra psycopg connect_args (not
    just truncate the name, as the sixteenth round's "#" case did). The fix spans both files:
    RuntimeIdentity.database_url (runner.py) percent-encodes the db-name path segment -- the one
    DSN component make_url() does not auto-decode, unlike userinfo -- and atoms_proof.py's real
    _build_engine() decodes it back after make_url() before handing it to psycopg (as of the
    eighteenth round, only when told to via decode_database_name=True -- see _build_engine()'s
    own docstring for why this is no longer an unconditional guess). Exercise both halves
    together through the real consumer (not string parsing): sixteenth round's "#" case plus
    every other previously-fixed reserved credential character, and this round's "?" case,
    asserting no extra connect_args got injected. Also covers the eighteenth round's own
    password-space finding (finding 3): a literal space in ANYTOOLAI_POSTGRES_PASSWORD must
    survive the real consumer path unmangled."""
    atoms_proof = load_atoms_proof_module()

    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setenv("ANYTOOLAI_POSTGRES_USER", "devuser")

    reserved_db_names = [
        "mydb#frag",
        "my db",
        "my@db",
        "my:db",
        "my/db",
        "my%db",
        "mydb?sslmode=disable",
        "plaindb",
    ]
    for password in ("devpassword", "pass word"):
        monkeypatch.setenv("ANYTOOLAI_POSTGRES_PASSWORD", password)
        for db_name in reserved_db_names:
            monkeypatch.setenv("ANYTOOLAI_POSTGRES_DB", db_name)

            engine = atoms_proof._build_engine(identity.database_url, decode_database_name=True)
            connect_args = engine.dialect.create_connect_args(engine.url)[1]

            assert connect_args["dbname"] == db_name, db_name
            assert connect_args["password"] == password, password
            assert connect_args["host"] == "127.0.0.1"
            assert connect_args["port"] == 15555
            assert connect_args["user"] == "devuser"
            non_connection_keys = set(connect_args) - {
                "host",
                "port",
                "user",
                "password",
                "dbname",
                "context",
            }
            assert not non_connection_keys, (
                f"{db_name!r} injected extra connect_args: {non_connection_keys}"
            )


def test_prod_compose_command_uses_fixed_project_and_prod_files(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(runner, "PROD_ENV_FILE", tmp_path / "does-not-exist.env")

    command = runner._prod_compose_command("ps")

    assert command == [
        "docker",
        "compose",
        "--project-name",
        runner.PROD_COMPOSE_PROJECT,
        "-f",
        str(runner.COMPOSE_FILE),
        "-f",
        str(runner.COMPOSE_PROD_FILE),
        "ps",
    ]


def test_prod_compose_command_passes_env_file_when_present(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    env_file = tmp_path / ".env.prod"
    env_file.write_text("ANYTOOLAI_POSTGRES_USER=produser\n")
    monkeypatch.setattr(runner, "PROD_ENV_FILE", env_file)

    command = runner._prod_compose_command("ps")

    assert command == [
        "docker",
        "compose",
        "--project-name",
        runner.PROD_COMPOSE_PROJECT,
        "--env-file",
        str(env_file),
        "-f",
        str(runner.COMPOSE_FILE),
        "-f",
        str(runner.COMPOSE_PROD_FILE),
        "ps",
    ]


def test_vps_135_selector_appends_overlay_only_to_live_compose(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(runner, "PROD_ENV_FILE", runner.ROOT / "does-not-exist.env")

    live = runner._prod_live_compose_command(
        "up", env={"ANYTOOLAI_VPS_135_NETWORKS": "1"}
    )
    fake = runner._prod_fake_compose_command("up")

    assert str(runner.COMPOSE_VPS_135_FILE) in live
    assert str(runner.COMPOSE_VPS_135_FILE) not in fake


def test_prod_up_rejects_unknown_vps_135_selector_before_compose(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: PROD_LIVE_VALUES | {"ANYTOOLAI_VPS_135_NETWORKS": "yes"},
    )
    monkeypatch.setattr(
        runner, "_prod_stack_running", lambda: pytest.fail("invalid selector reached Compose")
    )

    # Test selector validation independently of OS lock acquisition, covered separately.
    assert runner._prod_up_locked() == 2
    assert "ANYTOOLAI_VPS_135_NETWORKS" in capsys.readouterr().err


def test_dev_compose_command_never_passes_prod_env_file(monkeypatch, tmp_path) -> None:
    # Dev must never pick up prod secrets from .env.prod, even if it exists on disk.
    runner = load_runner_module()
    env_file = tmp_path / ".env.prod"
    env_file.write_text("ANYTOOLAI_POSTGRES_USER=produser\n")
    monkeypatch.setattr(runner, "PROD_ENV_FILE", env_file)
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)

    command = runner._compose_command(identity, "ps")

    assert "--env-file" not in command


def test_prod_stack_running_reflects_compose_ps_output(monkeypatch) -> None:
    runner = load_runner_module()

    class Result:
        def __init__(self, stdout: str) -> None:
            self.stdout = stdout
            self.returncode = 0

    monkeypatch.setattr(
        runner.subprocess, "run", lambda *args, **kwargs: Result("container-id-123\n")
    )
    assert runner._prod_stack_running() is True

    monkeypatch.setattr(runner.subprocess, "run", lambda *args, **kwargs: Result(""))
    assert runner._prod_stack_running() is False


def test_prod_stack_running_propagates_timeout(monkeypatch) -> None:
    runner = load_runner_module()

    def fake_run(*args, **kwargs):
        assert kwargs["timeout"] == runner.COMPOSE_STACK_QUERY_TIMEOUT_SECONDS
        raise runner.subprocess.TimeoutExpired(
            cmd="docker compose ps -q",
            timeout=runner.COMPOSE_STACK_QUERY_TIMEOUT_SECONDS,
        )

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    with pytest.raises(runner.subprocess.TimeoutExpired):
        runner._prod_stack_running()


def test_prod_fake_up_fails_fast_when_docker_daemon_is_wedged(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_PROD_API_PORT", raising=False)

    def fake_prod_stack_running(_env):
        raise runner.subprocess.TimeoutExpired(
            cmd="docker compose ps -q",
            timeout=runner.COMPOSE_STACK_QUERY_TIMEOUT_SECONDS,
        )

    monkeypatch.setattr(runner, "_prod_fake_stack_running", fake_prod_stack_running)
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: (_ for _ in ()).throw(AssertionError("compose must not run")),
    )

    assert runner.prod_fake_up() == 1
    error = capsys.readouterr().err
    assert "PROD003" in error
    assert f"{runner.COMPOSE_STACK_QUERY_TIMEOUT_SECONDS:g}s" in error


def test_prod_fake_up_fails_before_compose_when_port_is_occupied(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_PROD_API_PORT", raising=False)
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: port != 8000)
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: (_ for _ in ()).throw(AssertionError("compose must not run")),
    )

    assert runner.prod_fake_up() == 1


def test_prod_fake_up_resolves_and_checks_both_ports(monkeypatch) -> None:
    runner = load_runner_module()
    resolved_env = runner.runner_env() | {
        "ANYTOOLAI_PROD_API_PORT": "18900",
        "ANYTOOLAI_PROD_WEB_PORT": "19300",
    }
    monkeypatch.setattr(runner, "_resolved_env_file", lambda path: resolved_env)
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "_prod_fake_ready", lambda **kwargs: 0)
    checked_ports: list[int] = []
    commands: list[list[str]] = []
    monkeypatch.setattr(
        runner,
        "port_available",
        lambda port: checked_ports.append(port) or True,
    )
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: commands.append(list(command)) or 0,
    )

    assert runner.prod_fake_up() == 0
    assert checked_ports == [18900, 19300]
    project_index = commands[0].index("--project-name")
    assert commands[0][project_index + 1] == runner.PROD_FAKE_COMPOSE_PROJECT
    assert runner.PROD_FAKE_COMPOSE_PROJECT != runner.PROD_COMPOSE_PROJECT


def test_prod_fake_up_ignores_leftover_dev_port_override(monkeypatch) -> None:
    runner = load_runner_module()
    # A leftover ANYTOOLAI_API_PORT from an earlier `dev-up` in the same shell must not
    # change which ports prod checks/binds — prod has its own production port variables.
    monkeypatch.setenv("ANYTOOLAI_API_PORT", "18123")
    monkeypatch.delenv("ANYTOOLAI_PROD_API_PORT", raising=False)
    monkeypatch.delenv("ANYTOOLAI_PROD_WEB_PORT", raising=False)
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "_prod_fake_ready", lambda **kwargs: 0)
    checked_ports: list[int] = []
    monkeypatch.setattr(
        runner,
        "port_available",
        lambda port: checked_ports.append(port) or True,
    )
    monkeypatch.setattr(runner, "run_with_env", lambda command, env: 0)

    assert runner.prod_fake_up() == 0
    assert checked_ports == [8000, 3000]


def test_prod_fake_up_skips_port_check_when_fake_stack_already_running(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_PROD_API_PORT", raising=False)
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: True)
    monkeypatch.setattr(runner, "_prod_fake_ready", lambda **kwargs: 0)
    monkeypatch.setattr(
        runner,
        "port_available",
        lambda port: (_ for _ in ()).throw(AssertionError("must not check ports on redeploy")),
    )
    commands: list[list[str]] = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: commands.append(list(command)) or 0,
    )

    assert runner.prod_fake_up() == 0
    assert commands[0][-4:] == ["up", "-d", "--build", "--remove-orphans"]
    project_index = commands[0].index("--project-name")
    assert commands[0][project_index + 1] == runner.PROD_FAKE_COMPOSE_PROJECT


def test_prod_status_and_down_work_without_deployment_inputs(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    env_file = tmp_path / ".env.prod"
    env_file.write_text("malformed production env file\n", encoding="utf-8")
    monkeypatch.setattr(runner, "PROD_ENV_FILE", env_file)
    monkeypatch.setattr(
        runner, "_prod_deployment_lock_path", lambda: tmp_path / "prod-deployment.lock"
    )
    for name in (
        "ANYTOOLAI_POSTGRES_USER",
        "ANYTOOLAI_POSTGRES_PASSWORD",
        "ANYTOOLAI_POSTGRES_DB",
        "ANYTOOLAI_ENABLED_PRODUCT_IDS",
        "ANYTOOLAI_PROD_WORKER_MEMORY_LIMIT",
    ):
        monkeypatch.delenv(name, raising=False)
    commands: list[list[str]] = []
    environments: list[dict[str, str]] = []
    timeouts: list[float | None] = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, timeout=None: (
            commands.append(list(command))
            or environments.append(env)
            or timeouts.append(timeout)
            or 0
        ),
    )

    assert runner.prod_status() == 0
    assert runner.prod_down() == 0
    assert all(runner.PROD_COMPOSE_PROJECT in command for command in commands)
    assert commands[0][-1] == "ps"
    assert commands[1][-2:] == ["down", "--remove-orphans"]
    assert all("--env-file" not in command for command in commands)
    assert all(env["ANYTOOLAI_ENABLED_PRODUCT_IDS"] == "kernel_demo" for env in environments)
    assert all(env["ANYTOOLAI_PROD_WORKER_MEMORY_LIMIT"] == "512M" for env in environments)
    assert all(env["ANYTOOLAI_POSTGRES_PASSWORD"] == "control-only" for env in environments)
    assert timeouts == [
        runner.COMPOSE_QUERY_TIMEOUT_SECONDS,
        runner.COMPOSE_TEARDOWN_TIMEOUT_SECONDS,
    ]


def test_prod_fake_up_builds_and_removes_orphans(monkeypatch) -> None:
    runner = load_runner_module()
    resolved_env = {
        "ANYTOOLAI_PROD_API_PORT": "18000",
        "ANYTOOLAI_PROD_WEB_PORT": "13000",
        "ANYTOOLAI_WEB_BASE_PATH": "/tools",
        "ANYTOOLAI_VPS_135_NETWORKS": "1",
    }
    monkeypatch.setattr(runner, "_resolved_env_file", lambda path: resolved_env)
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    ready_environments = []
    monkeypatch.setattr(
        runner, "_prod_fake_ready", lambda *, env: ready_environments.append(env) or 0
    )
    commands: list[list[str]] = []
    environments: list[dict[str, str]] = []
    timeouts: list[float | None] = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, timeout=None: (
            commands.append(list(command)) or environments.append(env) or timeouts.append(timeout) or 0
        ),
    )

    assert runner.prod_fake_up() == 0
    assert commands[0][-4:] == ["up", "-d", "--build", "--remove-orphans"]
    assert environments == [resolved_env]
    assert ready_environments == [resolved_env]
    assert resolved_env["ANYTOOLAI_WEB_BASE_PATH"] == ""
    assert str(runner.COMPOSE_VPS_135_FILE) not in commands[0]
    # Deliberately unbounded: --build can legitimately take minutes on a cold build.
    assert timeouts == [None]


@pytest.mark.parametrize("policy_url", [None, "", "javascript:alert(1)"])
def test_prod_fake_up_uses_only_base_and_prod_compose(monkeypatch, policy_url) -> None:
    runner = load_runner_module()
    values = {} if policy_url is None else {"ANYTOOLAI_PRIVACY_POLICY_URL": policy_url}
    monkeypatch.setattr(runner, "_resolved_env_file", lambda path: values)
    monkeypatch.setattr(
        runner,
        "_validate_public_privacy_policy_url",
        lambda env: pytest.fail("fake smoke validated public URL"),
    )
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "_prod_fake_ready", lambda *, env: 0)
    commands: list[list[str]] = []
    monkeypatch.setattr(runner, "run_with_env", lambda command, env: commands.append(list(command)) or 0)

    assert runner.COMMANDS["prod-fake-up"]() == 0
    assert len(commands) == 1
    assert str(runner.COMPOSE_FILE) in commands[0]
    assert str(runner.COMPOSE_PROD_FILE) in commands[0]
    assert str(runner.COMPOSE_LIVE_FILE) not in commands[0]
    assert commands[0][-4:] == ["up", "-d", "--build", "--remove-orphans"]


SYNTHETIC_PORTAL_CONNECTION_ENV = {
    "ANYTOOLAI_PORTAL_SERVICE_TOKEN": "any950-current-inbound-token-0123456789abcdef",
    "ANYTOOLAI_PORTAL_SERVICE_TOKEN_PREVIOUS": "any950-previous-inbound-token-0123456789abcdef",
    "ANYTOOLAI_PORTAL_ACCESS_SERVICE_TOKEN": "any950-outbound-access-token-0123456789abcdef",
    "ANYTOOLAI_PORTAL_BASE_URL": "https://portal.any950.invalid",
    "NEXT_PUBLIC_PORTAL_AUTHORIZE_URL": "https://portal.any950.invalid/authorize",
}


def test_prod_fake_up_does_not_pass_live_secrets_to_compose(monkeypatch, tmp_path):
    runner = load_runner_module()
    env_file = tmp_path / ".env.prod"
    env_file.write_text("OPENAI_API_KEY=real-key-must-not-reach-fake-worker\n", encoding="utf-8")
    monkeypatch.setattr(runner, "PROD_ENV_FILE", env_file)
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: {
            "ANYTOOLAI_PROD_API_PORT": "18000",
            "ANYTOOLAI_PROD_WEB_PORT": "13000",
            "ANYTOOLAI_POSTGRES_USER": "prod-user",
            "ANYTOOLAI_POSTGRES_PASSWORD": "prod-password",
            "ANYTOOLAI_POSTGRES_DB": "prod-db",
            "ANYTOOLAI_ENABLED_PRODUCT_IDS": "proposal_ai",
            "OPENAI_API_KEY": "real-key-must-not-reach-fake-worker",
            "ANYTOOLAI_PORTAL_USAGE_READ_ENABLED": "true",
            "ANYTOOLAI_PORTAL_ACCESS_INVALIDATION_ENABLED": "true",
            "ANYTOOLAI_PORTAL_EXHAUSTION_DELIVERY_ENABLED": "true",
            **SYNTHETIC_PORTAL_CONNECTION_ENV,
        },
    )
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "_prod_fake_ready", lambda *, env: 0)
    captured = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: captured.append((list(command), dict(env))) or 0,
    )

    assert runner.prod_fake_up() == 0
    command, env = captured[0]
    assert command[command.index("--env-file") + 1] == str(runner.PROD_FAKE_ENV_FILE)
    assert str(env_file) not in command
    assert env["OPENAI_API_KEY"] == ""
    assert env["ANYTOOLAI_ENABLED_PRODUCT_IDS"] == "kernel_demo"
    assert env["ANYTOOLAI_POSTGRES_PASSWORD"] == "smoke-only"
    for name in runner.PROD_FAKE_REMOVED_PORTAL_ENV:
        assert name not in env
    for name, value in runner.PROD_FAKE_DISABLED_PORTAL_ENV.items():
        assert env[name] == value
    assert env["ANYTOOLAI_PROD_API_PORT"] == "18000"
    for name, synthetic_value in SYNTHETIC_PORTAL_CONNECTION_ENV.items():
        assert all(synthetic_value not in value for value in env.values()), name


def test_prod_fake_up_removes_inherited_empty_portal_tokens(monkeypatch):
    # An empty bare Compose key still reaches the container and fails settings validation.
    runner = load_runner_module()
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: {name: "" for name in runner.PROD_FAKE_REMOVED_PORTAL_ENV},
    )
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "_prod_fake_ready", lambda *, env: 0)
    captured = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: captured.append(dict(env)) or 0
    )

    assert runner.prod_fake_up() == 0
    assert all(name not in captured[0] for name in runner.PROD_FAKE_REMOVED_PORTAL_ENV)


def test_prod_fake_compose_command_pins_empty_env_file():
    runner = load_runner_module()

    assert runner.PROD_FAKE_ENV_FILE.is_file()
    assert [
        line
        for line in runner.PROD_FAKE_ENV_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ] == []
    command = runner._prod_fake_compose_command("down")
    env_file_index = command.index("--env-file")
    assert command[env_file_index + 1] == str(runner.PROD_FAKE_ENV_FILE)


def test_prod_fake_down_allows_worker_stop_grace(monkeypatch):
    runner = load_runner_module()
    timeouts = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, timeout=None: timeouts.append(timeout) or 0,
    )

    assert runner.prod_fake_down() == 0
    assert timeouts == [runner.COMPOSE_TEARDOWN_TIMEOUT_SECONDS]


PROD_PREFLIGHT_ERROR_EXIT_CODE = 2
PROD_LIVE_VALUES = {
    "ANYTOOLAI_POSTGRES_USER": "ci",
    "ANYTOOLAI_POSTGRES_PASSWORD": "private-db-value",
    "ANYTOOLAI_POSTGRES_DB": "ci",
    "OPENAI_API_KEY": "private-openai-value",
    "ANYTOOLAI_LLM_HTTPS_PROXY": "http://private-proxy-value@proxy:3128",
    "ANYTOOLAI_ENABLED_PRODUCT_IDS": "proposal_ai",
    "ANYTOOLAI_UNMETERED_PRODUCT_IDS": "proposal_ai",
    "ANYTOOLAI_PROD_WORKER_MEMORY_LIMIT": "768M",
    "ANYTOOLAI_PRIVACY_POLICY_URL": "https://example.com/privacy",
}


def test_prod_deployment_lock_rejects_second_holder_and_releases(
    monkeypatch, tmp_path
) -> None:
    runner = load_runner_module()
    lock_path = tmp_path / "prod-deployment.lock"
    monkeypatch.setattr(runner, "_prod_deployment_lock_path", lambda: lock_path)

    with runner._prod_deployment_lock():
        with pytest.raises(runner.ProductionDeploymentLockError, match="another prod-up"):
            with runner._prod_deployment_lock():
                pytest.fail("second production deploy acquired the host lock")

    # A completed/aborted process leaves only an unlocked marker file, never stale ownership.
    with runner._prod_deployment_lock():
        pass


def test_prod_down_refuses_concurrent_deploy_before_compose(
    monkeypatch, tmp_path, capsys
) -> None:
    runner = load_runner_module()
    lock_path = tmp_path / "prod-deployment.lock"
    monkeypatch.setattr(runner, "_prod_deployment_lock_path", lambda: lock_path)
    monkeypatch.setattr(
        runner,
        "_prod_down_locked",
        lambda: pytest.fail("concurrent prod-down reached Compose teardown"),
    )

    with runner._prod_deployment_lock():
        assert runner.prod_down() == 1

    output = capsys.readouterr()
    assert "PROD007" in output.err
    assert "another prod-up is already running" in output.err


def test_prod_up_refuses_concurrent_deploy_before_preflight(
    monkeypatch, tmp_path, capsys
) -> None:
    runner = load_runner_module()
    lock_path = tmp_path / "prod-deployment.lock"
    monkeypatch.setattr(runner, "_prod_deployment_lock_path", lambda: lock_path)
    monkeypatch.setattr(
        runner,
        "_deployment_inputs",
        lambda: pytest.fail("concurrent deploy reached production preflight"),
    )

    with runner._prod_deployment_lock():
        assert runner.prod_up() == 1

    output = capsys.readouterr()
    assert "PROD007" in output.err
    assert "another prod-up is already running" in output.err


@pytest.mark.parametrize("missing_name", list(PROD_LIVE_VALUES))
def test_prod_up_rejects_missing_required_value_before_compose(
    monkeypatch, missing_name, capsys
) -> None:
    runner = load_runner_module()
    values = PROD_LIVE_VALUES | {missing_name: ""}
    if missing_name == "ANYTOOLAI_UNMETERED_PRODUCT_IDS":
        del values[missing_name]
    monkeypatch.setattr(runner, "_resolved_env_file", lambda path: values)
    monkeypatch.setattr(
        runner, "_prod_stack_running", lambda: pytest.fail("preflight reached Compose")
    )
    monkeypatch.setattr(
        runner, "_build_deployment_profile", lambda *args: pytest.fail("preflight wrote profile")
    )

    assert runner.prod_up() == 2
    assert missing_name in capsys.readouterr().err


@pytest.mark.parametrize(
    "policy_url",
    [
        None, "   ", "/privacy", "//example.com/privacy", "javascript:alert(1)",
        "data:text/html,x", "ftp://example.com/privacy", "https://", "https://[invalid]/",
        "https://example.com:invalid/privacy", "https://example.com:65536/privacy",
        "https://bad%host/privacy", "https://bad^host/privacy",
        "\u0085https://example.com/privacy\u0085",
    ],
)
def test_prod_up_rejects_invalid_policy_before_profile_or_compose(monkeypatch, capsys, policy_url):
    runner = load_runner_module()
    values = dict(PROD_LIVE_VALUES)
    if policy_url is None:
        values.pop("ANYTOOLAI_PRIVACY_POLICY_URL")
    else:
        values["ANYTOOLAI_PRIVACY_POLICY_URL"] = policy_url
    monkeypatch.setattr(runner, "_resolved_env_file", lambda path: values)
    monkeypatch.setattr(
        runner,
        "_build_deployment_profile",
        lambda *args: pytest.fail("invalid policy built profile"),
    )
    monkeypatch.setattr(
        runner, "_prod_stack_running", lambda: pytest.fail("invalid policy reached Compose")
    )

    assert runner.prod_up() == PROD_PREFLIGHT_ERROR_EXIT_CODE
    assert "ANYTOOLAI_PRIVACY_POLICY_URL" in capsys.readouterr().err


@pytest.mark.parametrize(
    "policy_url",
    [
        "https://example.com/privacy", "http://example.com/privacy",
        " https://example.com/privacy ",
        "https://example.com/политика", "https://[2001:db8::1]:8443/privacy",
        "\ufeffhttps://example.com/privacy\ufeff",
    ],
)
def test_prod_up_passes_valid_policy_to_build_environment(monkeypatch, policy_url):
    runner = load_runner_module()
    values = PROD_LIVE_VALUES | {"ANYTOOLAI_PRIVACY_POLICY_URL": policy_url}
    monkeypatch.setattr(runner, "_resolved_env_file", lambda path: values)
    captured = []
    monkeypatch.setattr(
        runner, "_build_deployment_profile",
        lambda project, products, unmetered, env: (captured.append(env) or 1, None),
    )

    assert runner.prod_up() == 1
    assert captured[0]["ANYTOOLAI_PRIVACY_POLICY_URL"] == policy_url


@pytest.mark.parametrize(
    "failure", [FileNotFoundError("node"), subprocess.TimeoutExpired("node", 30)]
)
def test_prod_up_fails_closed_when_policy_validator_cannot_run(monkeypatch, capsys, failure):
    runner = load_runner_module()
    monkeypatch.setattr(runner, "_resolved_env_file", lambda path: dict(PROD_LIVE_VALUES))
    real_run = runner.subprocess.run

    def fail_validation(command, *args, **kwargs):
        if command[:2] == ["node", "--eval"]:
            raise failure
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", fail_validation)
    monkeypatch.setattr(
        runner,
        "_build_deployment_profile",
        lambda *args: pytest.fail("unchecked policy built profile"),
    )

    assert runner.prod_up() == PROD_PREFLIGHT_ERROR_EXIT_CODE
    assert "could not be validated with Node.js" in capsys.readouterr().err


def test_prod_maintenance_inputs_allow_missing_policy_url(monkeypatch):
    runner = load_runner_module()
    values = dict(PROD_LIVE_VALUES)
    values.pop("ANYTOOLAI_PRIVACY_POLICY_URL")
    monkeypatch.setattr(runner, "_resolved_env_file", lambda path: values)

    assert runner._deployment_inputs().enabled_product_ids == ("proposal_ai",)


@pytest.mark.parametrize(
    "invalid_list", ["proposal_ai,", ",proposal_ai", "proposal_ai,proposal_ai"]
)
def test_prod_up_rejects_malformed_product_lists(monkeypatch, invalid_list) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: PROD_LIVE_VALUES | {"ANYTOOLAI_ENABLED_PRODUCT_IDS": invalid_list},
    )
    monkeypatch.setattr(
        runner, "_prod_stack_running", lambda: pytest.fail("preflight reached Compose")
    )
    assert runner.prod_up() == 2


def test_prod_up_rejects_unmetered_product_outside_allowlist(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: PROD_LIVE_VALUES | {"ANYTOOLAI_UNMETERED_PRODUCT_IDS": "client_update_writer"},
    )
    monkeypatch.setattr(
        runner, "_prod_stack_running", lambda: pytest.fail("preflight reached Compose")
    )
    assert runner.prod_up() == 2


@pytest.mark.parametrize(
    "code_name",
    ["ANYTOOLAI_DEMO_ACCESS_CODE", "ANYTOOLAI_ATOM_LAB_ACCESS_CODE", "ANYTOOLAI_LIVE_CANARY_TOKEN"],
)
def test_prod_up_rejects_public_access_codes(monkeypatch, code_name) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner, "_resolved_env_file", lambda path: PROD_LIVE_VALUES | {code_name: "private-code"}
    )
    monkeypatch.setattr(
        runner, "_prod_stack_running", lambda: pytest.fail("preflight reached Compose")
    )
    assert runner.prod_up() == 2


def test_prod_up_prints_safe_canonical_selection_before_profile(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: PROD_LIVE_VALUES | {"ANYTOOLAI_UNMETERED_PRODUCT_IDS": ""},
    )
    monkeypatch.setattr(runner, "_build_deployment_profile", lambda *args: (1, None))
    assert runner.prod_up() == 1
    out = capsys.readouterr().out
    assert "Enabled products: proposal_ai" in out
    assert "Quota modes: proposal_ai=canonical" in out
    assert not any(
        secret in out
        for secret in ("private-db-value", "private-openai-value", "private-proxy-value")
    )


def test_prod_input_shell_empty_overrides_env_file(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    env_file = tmp_path / ".env.prod"
    env_file.write_text("ANYTOOLAI_UNMETERED_PRODUCT_IDS=proposal_ai\n", encoding="utf-8")
    monkeypatch.setattr(runner, "PROD_ENV_FILE", env_file)
    for name, value in PROD_LIVE_VALUES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ANYTOOLAI_UNMETERED_PRODUCT_IDS", "")

    inputs = runner._deployment_inputs()
    assert inputs.unmetered_product_ids == frozenset()
    assert inputs.quota_mode("proposal_ai") == "canonical"


def test_prod_up_builds_profile_before_live_compose_and_ready(monkeypatch) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(
        ("proposal_ai",),
        frozenset({"proposal_ai"}),
        PROD_LIVE_VALUES | {"ANYTOOLAI_VPS_135_NETWORKS": "1"},
    )
    manifest = {
        "generated_products_root": "C:/generated/products",
        "container_products_root": "/app/products",
        "profile_fingerprint": "fingerprint",
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_text_generation_v1",
                "quota_policy_ref": None,
            }
        },
    }
    events: list[str] = []
    monkeypatch.setattr(runner, "_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(
        runner, "_build_deployment_profile", lambda *args: (events.append("profile") or 0, manifest)
    )
    monkeypatch.setattr(runner, "_prod_stack_running", lambda: events.append("ps") or False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    commands: list[list[str]] = []
    environments: list[dict[str, str]] = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: (
            commands.append(list(command)) or environments.append(env) or events.append("up") or 0
        ),
    )
    def fake_prod_ready(**kwargs):
        assert kwargs["announce"] is False
        events.append("ready")
        return 0

    monkeypatch.setattr(runner, "prod_ready", fake_prod_ready)
    monkeypatch.setattr(
        runner, "_activate_deployment_profile",
        lambda project, manifest, **kwargs: events.append("activate"),
    )

    assert runner.prod_up() == 0
    assert events == ["profile", "ps", "up", "ready", "activate"]
    assert all(
        str(path) in commands[0]
        for path in (
            runner.COMPOSE_FILE,
            runner.COMPOSE_PROD_FILE,
            runner.COMPOSE_LIVE_FILE,
            runner.COMPOSE_VPS_135_FILE,
        )
    )
    assert environments[0]["ANYTOOLAI_DEPLOYMENT_PRODUCTS_ROOT"] == "C:/generated/products"
    assert environments[0]["ANYTOOLAI_DEPLOYMENT_MANIFEST_PATH"].endswith("manifest.json")
    assert environments[0]["ANYTOOLAI_DEPLOYMENT_PROFILE_FINGERPRINT"] == "fingerprint"
    assert environments[0]["ANYTOOLAI_DEPLOYMENT_ACTIVATION_NAME"] == "generated"
    assert environments[0]["ANYTOOLAI_DEPLOYMENT_STATE_ROOT"] == str(
        Path("C:/generated/products").parent.parent
    )
    assert "--force-recreate" in commands[0]
    assert environments[0]["ANYTOOLAI_ENABLED_PRODUCT_IDS"] == "proposal_ai"
    assert "ANYTOOLAI_UNMETERED_PRODUCT_IDS" not in commands[0]


@pytest.mark.parametrize(
    "failure",
    [BrokenPipeError("closed output"), KeyboardInterrupt()],
)
def test_prod_up_does_not_teardown_after_activation_if_announcement_fails(
    monkeypatch,
    failure: BaseException,
) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(
        ("proposal_ai",), frozenset({"proposal_ai"}), PROD_LIVE_VALUES.copy()
    )
    manifest = {
        "generated_products_root": "C:/generated/products",
        "profile_fingerprint": "f" * 64,
    }
    events: list[str] = []
    monkeypatch.setattr(runner, "_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "_build_deployment_profile", lambda *args: (0, manifest))
    monkeypatch.setattr(runner, "_prod_stack_running", lambda: True)
    monkeypatch.setattr(
        runner, "_prod_quiesce_locked", lambda *, resume_worker: events.append("drain") or 0
    )
    monkeypatch.setattr(runner, "run_with_env", lambda command, env: events.append("up") or 0)
    monkeypatch.setattr(
        runner, "prod_ready", lambda **kwargs: events.append("ready") or 0
    )
    monkeypatch.setattr(
        runner,
        "_activate_deployment_profile",
        lambda *args, **kwargs: events.append("activate"),
    )
    monkeypatch.setattr(
        runner,
        "_prod_down_locked",
        lambda: events.append("down") or pytest.fail("activated deployment must stay running"),
    )

    def fail_announcement(*args) -> None:
        events.append("announce")
        raise failure

    monkeypatch.setattr(runner, "_announce_production_ready", fail_announcement)

    with pytest.raises(type(failure)):
        runner.prod_up()

    assert events == ["drain", "up", "ready", "activate", "announce"]


def test_prod_up_source_build_does_not_replace_registry_when_drain_fails(monkeypatch):
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(
        ("proposal_ai",), frozenset({"proposal_ai"}), PROD_LIVE_VALUES.copy()
    )
    assert not inputs.compose_env.get("ANYTOOLAI_API_IMAGE")
    monkeypatch.setattr(runner, "_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(
        runner, "_build_deployment_profile", lambda *args: (
            0, {"generated_products_root": "C:/generated/products", "profile_fingerprint": "f" * 64},
        ),
    )
    monkeypatch.setattr(runner, "_prod_stack_running", lambda: True)

    def failed_drain(*, resume_worker):
        assert resume_worker
        return 1

    monkeypatch.setattr(runner, "_prod_quiesce_locked", failed_drain)
    monkeypatch.setattr(
        runner, "_start_prod_candidate", lambda *args: pytest.fail("replaced undrained registry")
    )
    monkeypatch.setattr(
        runner, "_stop_failed_prod_candidate", lambda: pytest.fail("stopped draining old worker")
    )
    assert runner.prod_up() == 1


def test_live_compose_gates_api_mutations_and_worker_on_activation_marker():
    runner = load_runner_module()
    live = yaml.safe_load(runner.COMPOSE_LIVE_FILE.read_text(encoding="utf-8"))
    state_root = "${ANYTOOLAI_DEPLOYMENT_STATE_ROOT:?deployment state root is required}"
    for service_name in ("platform-api", "platform-worker"):
        service = live["services"][service_name]
        assert service["environment"]["ANYTOOLAI_DEPLOYMENT_ACTIVATION_NAME"]
        assert service["environment"]["ANYTOOLAI_DEPLOYMENT_ACTIVATION_MARKER"] == (
            "/app/live-profile-state/active-profile"
        )
        assert any(
            volume.get("source") == state_root
            and volume.get("target") == "/app/live-profile-state"
            for volume in service["volumes"]
        )


@pytest.mark.skipif(os.name != "posix", reason="POSIX worker entrypoint")
def test_live_worker_entrypoint_waits_for_committed_profile(tmp_path):
    script = Path(__file__).resolve().parents[1] / "infra/docker/platform-worker-entrypoint.sh"
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    uv = binary_dir / "uv"
    uv.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        '  *check-deployment-profile-from-manifest*) touch "$PREFLIGHT_DONE";;\n'
        '  *anytoolai-platform-worker*) touch "$WORKER_STARTED";;\n'
        'esac\n',
        encoding="utf-8",
    )
    uv.chmod(0o755)
    marker = tmp_path / "active-profile"
    preflight = tmp_path / "preflight-done"
    started = tmp_path / "worker-started"
    env = os.environ | {
        "PATH": str(binary_dir) + os.pathsep + os.environ["PATH"],
        "PREFLIGHT_DONE": str(preflight),
        "WORKER_STARTED": str(started),
        "ANYTOOLAI_DEPLOYMENT_PROFILE_FINGERPRINT": "test-fingerprint",
        "ANYTOOLAI_ENABLED_PRODUCT_IDS": "proposal_ai",
        "ANYTOOLAI_UNMETERED_PRODUCT_IDS": "",
        "ANYTOOLAI_DEPLOYMENT_ACTIVATION_NAME": "freelancer-suite.expected",
        "ANYTOOLAI_DEPLOYMENT_ACTIVATION_MARKER": str(marker),
    }
    process = subprocess.Popen(["sh", str(script)], env=env, cwd=tmp_path)
    try:
        for _ in range(50):
            if preflight.exists() or process.poll() is not None:
                break
            time.sleep(0.05)
        assert preflight.exists()
        assert process.poll() is None
        assert not started.exists()
        marker.write_text("freelancer-suite.previous\n", encoding="utf-8")
        time.sleep(0.2)
        assert not started.exists()
        marker.write_text("freelancer-suite.expected\n", encoding="utf-8")
        assert process.wait(timeout=5) == 0
        assert started.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


@pytest.mark.parametrize("up_exit,ready_exit", [(1, None), (0, 1)])
def test_prod_up_stops_candidate_after_start_or_readiness_failure(
    monkeypatch, up_exit, ready_exit
) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(
        ("proposal_ai",), frozenset({"proposal_ai"}), PROD_LIVE_VALUES.copy()
    )
    events: list[str] = []
    monkeypatch.setattr(runner, "_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(
        runner, "_build_deployment_profile",
        lambda *args: (
            0,
            {"generated_products_root": "C:/generated/products", "profile_fingerprint": "f" * 64},
        ),
    )
    monkeypatch.setattr(runner, "_prod_stack_running", lambda: True)
    monkeypatch.setattr(
        runner, "_prod_quiesce_locked", lambda *, resume_worker: events.append("drain") or 0
    )
    monkeypatch.setattr(runner, "run_with_env", lambda command, env: events.append("up") or up_exit)
    monkeypatch.setattr(
        runner, "prod_ready", lambda **kwargs: events.append("ready") or ready_exit
    )
    monkeypatch.setattr(runner, "_prod_down_locked", lambda: events.append("down") or 0)
    monkeypatch.setattr(
        runner, "_activate_deployment_profile",
        lambda *args, **kwargs: pytest.fail("failed candidate must not become active"),
    )

    assert runner.prod_up() == 1
    assert events == (["drain", "up", "down"] if up_exit else ["drain", "up", "ready", "down"])


@pytest.mark.parametrize("interrupt_at", ["up", "ready"])
def test_prod_up_stops_candidate_on_interrupt_before_activation(
    monkeypatch, interrupt_at: str
) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(
        ("proposal_ai",), frozenset({"proposal_ai"}), PROD_LIVE_VALUES.copy()
    )
    events: list[str] = []
    monkeypatch.setattr(runner, "_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(
        runner,
        "_build_deployment_profile",
        lambda *args: (
            0,
            {"generated_products_root": "C:/generated/products", "profile_fingerprint": "f" * 64},
        ),
    )
    monkeypatch.setattr(runner, "_prod_stack_running", lambda: True)
    monkeypatch.setattr(
        runner, "_prod_quiesce_locked", lambda *, resume_worker: events.append("drain") or 0
    )

    def run(command, env, **kwargs):
        events.append("up")
        if interrupt_at == "up":
            raise KeyboardInterrupt
        return 0

    monkeypatch.setattr(runner, "run_with_env", run)
    monkeypatch.setattr(
        runner,
        "prod_ready",
        lambda **kwargs: events.append("ready") or (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    monkeypatch.setattr(runner, "_prod_down_locked", lambda: events.append("down") or 0)
    monkeypatch.setattr(
        runner,
        "_activate_deployment_profile",
        lambda *args, **kwargs: pytest.fail("interrupted candidate must not become active"),
    )

    with pytest.raises(KeyboardInterrupt):
        runner.prod_up()

    assert events == (["drain", "up", "down"] if interrupt_at == "up" else ["drain", "up", "ready", "down"])


def test_prod_up_keeps_stack_when_cleanup_is_interrupted_after_commit(
    monkeypatch, tmp_path: Path
) -> None:
    runner = load_runner_module()
    profile = tmp_path / "freelancer-suite"
    old = tmp_path / (profile.name + "." + "a" * 32)
    new = tmp_path / (profile.name + "." + "b" * 32)
    (old / "products").mkdir(parents=True)
    (new / "products").mkdir(parents=True)
    inputs = runner.DeploymentInputs(
        ("proposal_ai",), frozenset({"proposal_ai"}), PROD_LIVE_VALUES.copy()
    )
    manifest = {"generated_products_root": str(new / "products"), "profile_fingerprint": "f" * 64}
    events: list[str] = []
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: profile)
    monkeypatch.setattr(runner, "_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "_build_deployment_profile", lambda *args: (0, manifest))
    monkeypatch.setattr(runner, "_prod_stack_running", lambda: True)
    monkeypatch.setattr(
        runner, "_prod_quiesce_locked", lambda *, resume_worker: events.append("drain") or 0
    )
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, **kwargs: events.append("up") or 0,
    )
    monkeypatch.setattr(runner, "prod_ready", lambda **kwargs: events.append("ready") or 0)
    monkeypatch.setattr(
        runner,
        "_prod_down_locked",
        lambda: events.append("down") or pytest.fail("committed deployment must stay running"),
    )

    def interrupt_cleanup(path: Path) -> None:
        events.append("prune")
        raise KeyboardInterrupt

    monkeypatch.setattr(runner.shutil, "rmtree", interrupt_cleanup)

    with pytest.raises(KeyboardInterrupt):
        runner.prod_up()

    assert events == ["drain", "up", "ready", "prune"]
    assert (tmp_path / "active-profile").read_text(encoding="utf-8").strip() == new.name


def test_prod_ready_checks_web_and_identical_container_profiles(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(
        ("proposal_ai",), frozenset(), PROD_LIVE_VALUES | {"ANYTOOLAI_UNMETERED_PRODUCT_IDS": ""}
    )
    manifest = _production_manifest()
    urls, commands = _record_readiness_checks(monkeypatch, runner)

    assert runner.prod_ready(inputs=inputs, manifest=manifest) == 0
    assert urls == [
        "http://127.0.0.1:8000/health",
        "http://127.0.0.1:3000/",
        "http://127.0.0.1:3000/v1/products/proposal_ai/runtime-config",
    ]
    assert len(commands) == 2
    assert (
        commands[0][commands[0].index("python") + 1 :]
        == commands[1][commands[1].index("python") + 1 :]
    )
    assert all(
        str(path) in command
        for command in commands
        for path in (runner.COMPOSE_FILE, runner.COMPOSE_PROD_FILE, runner.COMPOSE_LIVE_FILE)
    )
    assert "client_update_writer" not in " ".join(commands[0])
    assert "Production environment is ready" in capsys.readouterr().out


def test_prod_ready_uses_web_base_path_and_vps_overlay(monkeypatch) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(
        ("proposal_ai",),
        frozenset(),
        PROD_LIVE_VALUES
        | {
            "ANYTOOLAI_UNMETERED_PRODUCT_IDS": "",
            "ANYTOOLAI_WEB_BASE_PATH": "/tools",
            "ANYTOOLAI_VPS_135_NETWORKS": "1",
        },
    )
    manifest = _production_manifest()
    urls, commands = _record_readiness_checks(monkeypatch, runner)

    assert runner.prod_ready(inputs=inputs, manifest=manifest) == 0
    assert urls[1] == "http://127.0.0.1:3000/tools"
    assert all(str(runner.COMPOSE_VPS_135_FILE) in command for command in commands)


def test_prod_ready_rejects_failed_container_check_without_ready_output(
    monkeypatch, capsys
) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(("proposal_ai",), frozenset(), PROD_LIVE_VALUES.copy())
    manifest = {
        "generated_products_root": "C:/generated/products",
        "container_products_root": "/app/products",
        "profile_fingerprint": "fingerprint",
        "unmetered_product_ids": [],
        "source_products_root": "C:/source/products",
        "source_fingerprint": "source-fingerprint",
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_text_generation_v1",
                "quota_policy_ref": None,
            }
        },
    }
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: True)
    monkeypatch.setattr(runner, "_check_source_fingerprint", lambda manifest, env: 0)
    monkeypatch.setattr(runner, "run_with_env", lambda command, env: 1)

    assert runner.prod_ready(inputs=inputs, manifest=manifest) == 1
    assert "Production environment is ready" not in capsys.readouterr().out


def test_prod_ready_rejects_fake_provider_expectation(monkeypatch) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(("proposal_ai",), frozenset(), PROD_LIVE_VALUES.copy())
    manifest = {
        "generated_products_root": "C:/generated/products",
        "container_products_root": "/app/products",
        "profile_fingerprint": "fingerprint",
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_fake_provider_v1",
                "quota_policy_ref": None,
            }
        },
    }
    monkeypatch.setattr(
        runner, "_wait_for_http_ok", lambda url, timeout: pytest.fail("fake policy reached health")
    )

    assert runner.prod_ready(inputs=inputs, manifest=manifest) == 2


@pytest.mark.parametrize(
    "enabled,unmetered",
    [(("client_update_writer",), frozenset()), (("proposal_ai",), frozenset({"proposal_ai"}))],
)
def test_prod_ready_rejects_stale_profile_selection(monkeypatch, enabled, unmetered) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(enabled, unmetered, PROD_LIVE_VALUES.copy())
    manifest = {
        "generated_products_root": "C:/generated/products",
        "container_products_root": "/app/products",
        "profile_fingerprint": "fingerprint",
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_text_generation_v1",
                "quota_policy_ref": "proposal_ai.guest_quota_v1",
            }
        },
    }
    monkeypatch.setattr(
        runner,
        "_wait_for_http_ok",
        lambda url, timeout: pytest.fail("stale profile reached health"),
    )
    assert runner.prod_ready(inputs=inputs, manifest=manifest) == 2


def test_prod_ready_rejects_old_unmetered_manifest_after_canonical_switch(monkeypatch) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(
        ("proposal_ai",), frozenset(), PROD_LIVE_VALUES | {"ANYTOOLAI_UNMETERED_PRODUCT_IDS": ""}
    )
    manifest = {
        "generated_products_root": "C:/generated/products",
        "container_products_root": "/app/products",
        "profile_fingerprint": "fingerprint",
        "source_products_root": "C:/source/products",
        "source_fingerprint": "source-fingerprint",
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_text_generation_v1",
                "quota_policy_ref": None,
            }
        },
        "unmetered_product_ids": ["proposal_ai"],
    }
    monkeypatch.setattr(
        runner,
        "_wait_for_http_ok",
        lambda url, timeout: pytest.fail("stale profile reached health"),
    )
    assert runner.prod_ready(inputs=inputs, manifest=manifest) == 2


def test_prod_ready_rejects_changed_canonical_source(monkeypatch) -> None:
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(("proposal_ai",), frozenset(), PROD_LIVE_VALUES.copy())
    manifest = {
        "generated_products_root": "C:/generated/products",
        "container_products_root": "/app/products",
        "profile_fingerprint": "fingerprint",
        "source_products_root": "C:/source/products",
        "source_fingerprint": "source-fingerprint",
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_text_generation_v1",
                "quota_policy_ref": "proposal_ai.guest_quota_v1",
            }
        },
        "unmetered_product_ids": [],
    }
    monkeypatch.setattr(runner, "_check_source_fingerprint", lambda manifest, env: 1)
    monkeypatch.setattr(
        runner,
        "_wait_for_http_ok",
        lambda url, timeout: pytest.fail("changed source reached health"),
    )
    assert runner.prod_ready(inputs=inputs, manifest=manifest) == 1


def test_prod_fake_up_calls_ready_after_successful_up(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_PROD_API_PORT", raising=False)
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "run_with_env", lambda command, env: 0)
    calls: list[str] = []
    monkeypatch.setattr(
        runner, "_prod_fake_ready", lambda **kwargs: calls.append("prod_ready") or 0
    )

    assert runner.prod_fake_up() == 0
    assert calls == ["prod_ready"]


def test_prod_fake_up_cleans_up_after_failed_readiness(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "run_with_env", lambda command, env: 0)
    monkeypatch.setattr(runner, "_prod_fake_ready", lambda **kwargs: 42)
    cleanup: list[str] = []
    monkeypatch.setattr(
        runner, "prod_fake_down", lambda: cleanup.append("prod-fake-down") or 0
    )

    assert runner.prod_fake_up() == 42
    assert cleanup == ["prod-fake-down"]


def test_prod_fake_up_skips_ready_check_and_cleans_up_when_compose_up_fails(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_PROD_API_PORT", raising=False)
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "run_with_env", lambda command, env: 1)
    cleanup: list[str] = []
    monkeypatch.setattr(
        runner, "prod_fake_down", lambda: cleanup.append("prod-fake-down") or 0
    )
    monkeypatch.setattr(
        runner,
        "_prod_fake_ready",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("must not poll readiness after failed up")
        ),
    )

    assert runner.prod_fake_up() == 1
    assert cleanup == ["prod-fake-down"]


@pytest.mark.parametrize("interrupt_at", ["up", "ready"])
def test_prod_fake_up_stops_candidate_on_interrupt(monkeypatch, interrupt_at: str) -> None:
    runner = load_runner_module()
    events: list[str] = []
    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: True)

    def run(command, env, **kwargs):
        events.append("up")
        if interrupt_at == "up":
            raise KeyboardInterrupt
        return 0

    def ready(**kwargs):
        events.append("ready")
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "run_with_env", run)
    monkeypatch.setattr(runner, "_prod_fake_ready", ready)
    monkeypatch.setattr(runner, "prod_fake_down", lambda: events.append("down") or 0)

    with pytest.raises(KeyboardInterrupt):
        runner.prod_fake_up()

    assert events == (["up", "down"] if interrupt_at == "up" else ["up", "ready", "down"])


def test_prod_fake_ready_waits_for_health(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_PROD_API_PORT", raising=False)
    monkeypatch.delenv("ANYTOOLAI_READY_TIMEOUT", raising=False)

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    requested_urls: list[str] = []

    def fake_urlopen(url, timeout):
        requested_urls.append(url)
        return Response()

    monkeypatch.setattr(runner.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(runner, "_prod_fake_root_services", lambda env: [])

    assert runner._prod_fake_ready() == 0
    assert requested_urls == [
        "http://127.0.0.1:8000/health",
        "http://127.0.0.1:3000/",
        "http://127.0.0.1:3000/v1/products/kernel_demo/runtime-config",
    ]


def test_prod_fake_ready_rejects_root_service(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: True)
    monkeypatch.setattr(runner, "_prod_fake_root_services", lambda env: ["web-mirror"])

    assert runner._prod_fake_ready() == 1
    assert "PROD010: web-mirror must run as a non-root user" in capsys.readouterr().err


def test_prod_fake_root_services_flags_uid_zero_and_failed_exec(monkeypatch) -> None:
    runner = load_runner_module()
    results = {"platform-worker": ("999\n", 0), "web-mirror": ("0\n", 0)}

    def fake_run(command, **kwargs):
        stdout, code = results[command[command.index("-T") + 1]]
        return subprocess.CompletedProcess(command, code, stdout, "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    assert runner._prod_fake_root_services({}) == ["web-mirror"]
    results["web-mirror"] = ("", 1)
    assert runner._prod_fake_root_services({}) == ["web-mirror"]
    results["web-mirror"] = ("1000\n", 0)
    assert runner._prod_fake_root_services({}) == []


def test_prod_fake_ready_rejects_unhealthy_web(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_READY_TIMEOUT", raising=False)
    monkeypatch.setattr(
        runner,
        "_wait_for_http_ok",
        lambda url, timeout: url != "http://127.0.0.1:3000/",
    )

    assert runner._prod_fake_ready() == 1
    assert "web readiness timed out" in capsys.readouterr().err


def test_prod_fake_ready_uses_prod_port_variable_not_dev_port(monkeypatch) -> None:
    runner = load_runner_module()
    # A leftover ANYTOOLAI_API_PORT from dev work in the same shell must not redirect
    # which port prod-ready polls — prod has its own ANYTOOLAI_PROD_API_PORT.
    monkeypatch.setenv("ANYTOOLAI_API_PORT", "18123")
    monkeypatch.setenv("ANYTOOLAI_PROD_API_PORT", "18900")
    monkeypatch.setenv("ANYTOOLAI_PROD_WEB_PORT", "19300")
    monkeypatch.delenv("ANYTOOLAI_READY_TIMEOUT", raising=False)
    monkeypatch.setattr(runner, "_prod_fake_root_services", lambda env: [])

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    requested_urls: list[str] = []
    monkeypatch.setattr(
        runner.urllib.request,
        "urlopen",
        lambda url, timeout: requested_urls.append(url) or Response(),
    )

    assert runner._prod_fake_ready() == 0
    assert requested_urls == [
        "http://127.0.0.1:18900/health",
        "http://127.0.0.1:19300/",
        "http://127.0.0.1:19300/v1/products/kernel_demo/runtime-config",
    ]


def test_prod_fake_ready_times_out_with_prod004(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("ANYTOOLAI_PROD_API_PORT", raising=False)
    monkeypatch.setenv("ANYTOOLAI_READY_TIMEOUT", "0")
    monkeypatch.setattr(
        runner.urllib.request,
        "urlopen",
        lambda url, timeout: (_ for _ in ()).throw(OSError("connection refused")),
    )

    assert runner._prod_fake_ready() == 1
    assert "PROD004" in capsys.readouterr().err


def test_prod_fake_ready_reports_prod001_for_invalid_port_override(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.setenv("ANYTOOLAI_PROD_API_PORT", "not-a-port")

    assert runner._prod_fake_ready() == 2
    assert "PROD001" in capsys.readouterr().err


def test_dev_smoke_invokes_kernel_demo_smoke_against_worktree_api_url(monkeypatch) -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    commands: list[list[str]] = []
    monkeypatch.setattr(runner, "run", lambda command: commands.append(list(command)) or 0)

    assert runner.dev_smoke() == 0
    assert commands == [
        [runner.sys.executable, "scripts/agent/kernel_demo_smoke.py", identity.api_url]
    ]


def test_dev_smoke_reports_dev001_for_invalid_port_override(monkeypatch, capsys) -> None:
    runner = load_runner_module()

    def fake_runtime_identity():
        raise ValueError("ANYTOOLAI_API_PORT must be an integer port")

    monkeypatch.setattr(runner, "runtime_identity", fake_runtime_identity)

    assert runner.dev_smoke() == 2
    assert "DEV001" in capsys.readouterr().err


def test_quick_check_dependency_fingerprint_changes_when_an_input_file_changes(
    monkeypatch, tmp_path
) -> None:
    """Code-review finding (#me 1): the fingerprint must actually reflect uv.lock/pyproject.toml
    content, not just their existence, or dependency-state drift would go undetected."""
    runner = load_runner_module()
    lock_file = tmp_path / "uv.lock"
    lock_file.write_text("original lock contents", encoding="utf-8")
    monkeypatch.setattr(runner, "QUICK_CHECK_DEPENDENCY_FINGERPRINT_INPUTS", [lock_file])

    before = runner.quick_check_dependency_fingerprint()
    lock_file.write_text("changed lock contents", encoding="utf-8")
    after = runner.quick_check_dependency_fingerprint()

    assert before != after


def test_quick_check_dependency_fingerprint_inputs_match_quick_check_module() -> None:
    """runner.py's QUICK_CHECK_DEPENDENCY_FINGERPRINT_INPUTS is a manually-kept-in-sync duplicate
    of quick_check.py's DEPENDENCY_FINGERPRINT_INPUTS (documented at both definitions -- neither
    script imports the other). A missed entry here means quick_check.py's bootstrap writes a
    marker fingerprint that runner.py's quick_check_venv_ready() can never match, so atoms-proof/
    live-canary fail with a spurious ENV001 even right after a successful bootstrap in the same
    CI job (caught live on the ANY-32 PR: freelancer-suite's pyproject.toml was added to
    quick_check.py's list but not here)."""
    runner = load_runner_module()
    quick_check = load_quick_check_module()

    assert (
        runner.QUICK_CHECK_DEPENDENCY_FINGERPRINT_INPUTS
        == quick_check.DEPENDENCY_FINGERPRINT_INPUTS
    )


def test_quick_check_venv_ready_rejects_stale_marker(monkeypatch, tmp_path) -> None:
    """Code-review finding (#me 1): a marker whose stored fingerprint no longer matches the
    current dependency inputs (e.g. after `git pull` changed uv.lock) must not be treated as
    ready -- .quick-check-venv is gitignored and survives such a pull untouched."""
    runner = load_runner_module()
    venv_python = tmp_path / "python"
    venv_python.touch()
    monkeypatch.setattr(runner, "quick_check_dependency_fingerprint", lambda: "current-fingerprint")

    (venv_python.parent / ".bootstrap-complete").write_text("stale-fingerprint", encoding="utf-8")
    assert runner.quick_check_venv_ready(venv_python) is False

    (venv_python.parent / ".bootstrap-complete").write_text("current-fingerprint", encoding="utf-8")
    assert runner.quick_check_venv_ready(venv_python) is True


def test_proof_script_fails_fast_when_quick_check_venv_missing(
    monkeypatch, tmp_path, capsys
) -> None:
    """ANY-390: on a fresh checkout that never ran quick-check, atoms-proof/live-canary must fail
    with a clear setup instruction instead of silently launching sys.executable and reproducing
    the PROOF000 missing-dependency bug -- shared by both commands via _run_proof_script()."""
    runner = load_runner_module()
    missing_venv_python = tmp_path / "does-not-exist" / "python"
    monkeypatch.setattr(runner, "quick_check_venv_python", lambda: missing_venv_python)
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: pytest.fail("subprocess must not launch")
    )

    assert runner.atoms_proof() == 2

    err = capsys.readouterr().err
    assert "ENV001" in err
    assert "quick-check" in err


def test_proof_script_fails_fast_when_quick_check_venv_incomplete(
    monkeypatch, tmp_path, capsys
) -> None:
    """ANY-390 round-4 code-review finding: a bootstrap interrupted mid-way can leave
    .quick-check-venv's python in place without every editable package installed -- exists()
    alone would wrongly treat that as ready and let the child fail deep with a raw
    ModuleNotFoundError instead of a clear ENV001."""
    runner = load_runner_module()
    venv_python = tmp_path / "python"
    venv_python.touch()
    monkeypatch.setattr(runner, "quick_check_venv_python", lambda: venv_python)
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: pytest.fail("subprocess must not launch")
    )

    assert runner.atoms_proof() == 2

    err = capsys.readouterr().err
    assert "ENV001" in err
    assert "quick-check" in err


def test_proof_script_fails_fast_when_quick_check_venv_dependency_state_is_stale(
    monkeypatch, tmp_path, capsys
) -> None:
    """Code-review finding (#me 1): .quick-check-venv is gitignored and survives pulls/branch
    switches -- a successful bootstrap followed by dependency-state drift (uv.lock or an editable
    project's pyproject.toml changing underneath it) must not be treated as ready, or
    atoms-proof/live-canary would launch a stale interpreter and hit PROOF000 instead of ENV001."""
    runner = load_runner_module()
    venv_python = tmp_path / "python"
    venv_python.touch()
    (venv_python.parent / ".bootstrap-complete").write_text(
        "fingerprint-from-a-past-bootstrap", encoding="utf-8"
    )
    monkeypatch.setattr(runner, "quick_check_venv_python", lambda: venv_python)
    monkeypatch.setattr(
        runner, "quick_check_dependency_fingerprint", lambda: "fingerprint-after-uv-lock-changed"
    )
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: pytest.fail("subprocess must not launch")
    )

    assert runner.atoms_proof() == 2

    err = capsys.readouterr().err
    assert "ENV001" in err
    assert "quick-check" in err


def test_atoms_proof_reports_dev001_for_invalid_port_override(
    monkeypatch, tmp_path, capsys
) -> None:
    runner = load_runner_module()
    venv_python = tmp_path / "python"
    venv_python.touch()
    (venv_python.parent / ".bootstrap-complete").write_text("test-fingerprint", encoding="utf-8")
    monkeypatch.setattr(runner, "quick_check_dependency_fingerprint", lambda: "test-fingerprint")
    monkeypatch.setattr(runner, "quick_check_venv_python", lambda: venv_python)

    def fake_runtime_identity():
        raise ValueError("ANYTOOLAI_API_PORT must be an integer port")

    monkeypatch.setattr(runner, "runtime_identity", fake_runtime_identity)

    assert runner.atoms_proof() == 2
    assert "DEV001" in capsys.readouterr().err


def test_atoms_proof_passes_database_url_via_env_not_argv(monkeypatch, tmp_path) -> None:
    """Fourteenth code review pass finding: identity.database_url can embed a real
    ANYTOOLAI_POSTGRES_PASSWORD override, so it must reach atoms_proof.py through the
    subprocess's environment (invisible to `ps`/process listings), not as a literal argv value
    -- the child only ever sees the *name* of the env var on its own command line."""
    runner = load_runner_module()
    venv_python = tmp_path / "python"
    venv_python.touch()
    (venv_python.parent / ".bootstrap-complete").write_text("test-fingerprint", encoding="utf-8")
    monkeypatch.setattr(runner, "quick_check_dependency_fingerprint", lambda: "test-fingerprint")
    monkeypatch.setattr(runner, "quick_check_venv_python", lambda: venv_python)
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    calls: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: calls.append((list(command), dict(env))) or 0,
    )

    assert runner.atoms_proof() == 0

    assert len(calls) == 1
    command, env = calls[0]
    assert identity.database_url not in command
    env_var_name = command[4]
    # Full argv, not just the database-url-env prefix: deleting --database-url-is-percent-
    # encoded would silently leave a reserved-character database name encoded on the wire, and
    # would have stayed green under the prior prefix-only assertion.
    assert command == [
        str(venv_python),
        "scripts/agent/atoms_proof.py",
        identity.api_url,
        "--database-url-env",
        env_var_name,
        "--database-url-is-percent-encoded",
    ]
    assert env[env_var_name] == identity.database_url


def test_atoms_proof_is_registered_in_commands() -> None:
    """Cheap regression against COMMANDS["atoms-proof"] silently pointing
    at the wrong function."""
    runner = load_runner_module()

    assert runner.COMMANDS["atoms-proof"] is runner.atoms_proof


def test_proof_script_uses_managed_venv_python_not_sys_executable(monkeypatch, tmp_path) -> None:
    """ANY-390 regression: atoms_proof()/live_canary() must launch their sibling script with
    .quick-check-venv's python, not sys.executable -- a bare system Python lacks platform-actions'
    markdown-it-py and fails with PROOF000 before any proof logic runs."""
    runner = load_runner_module()
    venv_python = tmp_path / "python"
    venv_python.touch()
    (venv_python.parent / ".bootstrap-complete").write_text("test-fingerprint", encoding="utf-8")
    monkeypatch.setattr(runner, "quick_check_dependency_fingerprint", lambda: "test-fingerprint")
    monkeypatch.setattr(runner, "quick_check_venv_python", lambda: venv_python)
    monkeypatch.setattr(runner.sys, "executable", "/usr/bin/python3")
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    calls: list[list[str]] = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: calls.append(list(command)) or 0
    )

    assert runner.atoms_proof() == 0

    assert calls[0][0] == str(venv_python)
    assert calls[0][0] != runner.sys.executable


def test_live_canary_fails_without_openai_api_key(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        runner,
        "runtime_identity",
        lambda: pytest.fail("live_canary must not touch Docker/DB without OPENAI_API_KEY"),
    )

    assert runner.live_canary() == 2
    assert "LIVE000" in capsys.readouterr().err


def test_live_canary_fails_without_live_canary_token(monkeypatch, capsys) -> None:
    """Code-review finding: the 14 live scenario_ids are config-flagged internal_only, so
    platform-api rejects every case without a token matching its own
    ANYTOOLAI_LIVE_CANARY_TOKEN -- fail clearly up front instead of letting every case fail
    LIVE-layer 404s one by one."""
    runner = load_runner_module()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("ANYTOOLAI_LIVE_CANARY_TOKEN", raising=False)
    monkeypatch.setattr(
        runner,
        "runtime_identity",
        lambda: pytest.fail("live_canary must not touch Docker/DB without a live-canary token"),
    )

    assert runner.live_canary() == 2
    assert "LIVE011" in capsys.readouterr().err


def test_atom_lab_live_canary_fails_without_atom_lab_access_code(monkeypatch, capsys) -> None:
    """ANY-467: protected Lab acceptance must fail before Docker/DB without its access code."""
    runner = load_runner_module()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ANYTOOLAI_LIVE_CANARY_TOKEN", "server-token")
    monkeypatch.setenv("ANYTOOLAI_LIVE_CANARY_SURFACE", "atom-lab")
    monkeypatch.delenv("ANYTOOLAI_ATOM_LAB_ACCESS_CODE", raising=False)
    monkeypatch.setattr(
        runner,
        "runtime_identity",
        lambda: pytest.fail("live_canary must not touch Docker/DB without the Lab access code"),
    )

    assert runner.live_canary() == 2
    assert "LIVE013" in capsys.readouterr().err


def test_atom_lab_live_canary_does_not_require_server_side_provider_secrets(monkeypatch) -> None:
    """The Lab client authenticates with its access code; provider secrets stay on the stack."""
    runner = load_runner_module()
    monkeypatch.setenv("ANYTOOLAI_LIVE_CANARY_SURFACE", "atom-lab")
    monkeypatch.setenv("ANYTOOLAI_ATOM_LAB_ACCESS_CODE", "lab-secret")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANYTOOLAI_LIVE_CANARY_TOKEN", raising=False)
    calls = []
    monkeypatch.setattr(
        runner,
        "_run_proof_script",
        lambda *args: calls.append(args) or 0,
    )

    assert runner.live_canary() == 0
    assert calls == [("scripts/agent/live_canary.py", "ANYTOOLAI_LIVE_CANARY_DATABASE_URL")]


def test_live_canary_reports_dev001_for_invalid_port_override(
    monkeypatch, tmp_path, capsys
) -> None:
    runner = load_runner_module()
    venv_python = tmp_path / "python"
    venv_python.touch()
    (venv_python.parent / ".bootstrap-complete").write_text("test-fingerprint", encoding="utf-8")
    monkeypatch.setattr(runner, "quick_check_dependency_fingerprint", lambda: "test-fingerprint")
    monkeypatch.setattr(runner, "quick_check_venv_python", lambda: venv_python)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ANYTOOLAI_LIVE_CANARY_TOKEN", "sekret")

    def fake_runtime_identity():
        raise ValueError("ANYTOOLAI_API_PORT must be an integer port")

    monkeypatch.setattr(runner, "runtime_identity", fake_runtime_identity)

    assert runner.live_canary() == 2
    assert "DEV001" in capsys.readouterr().err


def test_live_canary_passes_database_url_via_env_not_argv(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    venv_python = tmp_path / "python"
    venv_python.touch()
    (venv_python.parent / ".bootstrap-complete").write_text("test-fingerprint", encoding="utf-8")
    monkeypatch.setattr(runner, "quick_check_dependency_fingerprint", lambda: "test-fingerprint")
    monkeypatch.setattr(runner, "quick_check_venv_python", lambda: venv_python)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ANYTOOLAI_LIVE_CANARY_TOKEN", "sekret")
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    calls: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: calls.append((list(command), dict(env))) or 0,
    )

    assert runner.live_canary() == 0

    assert len(calls) == 1
    command, env = calls[0]
    assert identity.database_url not in command
    env_var_name = command[4]
    # Full argv, not just the database-url-env prefix: atoms_proof() passes
    # --database-url-is-percent-encoded for the same identity.database_url; live_canary() must
    # too, or a reserved-character ANYTOOLAI_POSTGRES_PASSWORD/_DB connects fine via atoms-proof
    # but silently fails to connect via live-canary on the same stack.
    assert command == [
        str(venv_python),
        "scripts/agent/live_canary.py",
        identity.api_url,
        "--database-url-env",
        env_var_name,
        "--database-url-is-percent-encoded",
    ]
    assert env[env_var_name] == identity.database_url
    # `code-review` nitpick: _run_proof_script()'s env comes from runner_env()
    # (os.environ.copy() plus a few extras), so the subprocess that actually makes the request
    # must inherit ANYTOOLAI_LIVE_CANARY_TOKEN from this test's own monkeypatched os.environ, not
    # just have it checked by live_canary()'s own upfront LIVE011 fail-fast.
    assert env["ANYTOOLAI_LIVE_CANARY_TOKEN"] == "sekret"


def test_prod_smoke_invokes_kernel_demo_smoke_against_prod_port(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.setenv("ANYTOOLAI_PROD_API_PORT", "18900")
    commands: list[list[str]] = []
    monkeypatch.setattr(runner, "run", lambda command: commands.append(list(command)) or 0)

    assert runner.prod_smoke() == 0
    assert commands == [
        [runner.sys.executable, "scripts/agent/kernel_demo_smoke.py", "http://127.0.0.1:18900"]
    ]


def test_prod_smoke_reports_prod001_for_invalid_port_override(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    monkeypatch.setenv("ANYTOOLAI_PROD_API_PORT", "not-a-port")

    assert runner.prod_smoke() == 2
    assert "PROD001" in capsys.readouterr().err


def test_dev_up_does_not_bound_the_build(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: tmp_path / "profile")
    marker = tmp_path / "active-profile"
    marker.write_text("previous-live-profile\n")
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "dev_ready", lambda: 0)
    timeouts: list[float | None] = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, timeout=None: timeouts.append(timeout) or 0,
    )

    assert runner.dev_up() == 0
    assert not marker.exists()
    # Deliberately unbounded: a cold image build can legitimately take minutes.
    assert timeouts == [None]


def test_run_with_env_reports_timeout_and_returns_124(monkeypatch, capsys) -> None:
    runner = load_runner_module()

    def fake_subprocess_run(*args, **kwargs):
        assert kwargs["timeout"] == 5
        raise runner.subprocess.TimeoutExpired(cmd=args[0], timeout=5)

    monkeypatch.setattr(runner.subprocess, "run", fake_subprocess_run)

    exit_code = runner.run_with_env(["docker", "compose", "ps"], {}, timeout=5)

    assert exit_code == 124
    assert "timed out after 5s" in capsys.readouterr().err


def test_run_with_env_has_no_timeout_by_default(monkeypatch) -> None:
    runner = load_runner_module()
    captured_kwargs = {}

    class Result:
        returncode = 0

    def fake_subprocess_run(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return Result()

    monkeypatch.setattr(runner.subprocess, "run", fake_subprocess_run)

    assert runner.run_with_env(["docker", "compose", "ps"], {}) == 0
    assert captured_kwargs["timeout"] is None


def test_dev_live_up_defaults_to_unmetered_and_other_commands_reject_live_options() -> None:
    runner = load_runner_module()
    args = runner.parse_args(["dev-live-up", "--product", "proposal_ai"])
    assert args.product == "proposal_ai"
    assert args.quota_mode == "unmetered"
    assert (
        runner.parse_args(
            ["dev-live-up", "--product", "proposal_ai", "--quota-mode", "canonical"]
        ).quota_mode
        == "canonical"
    )
    assert runner.main(["dev-up", "--product", "proposal_ai"]) == 2
    assert runner.main(["dev-up", "--quota-mode", "canonical"]) == 2


def test_dev_live_cli_applies_port_and_timeout_overrides_before_dispatch(monkeypatch) -> None:
    runner = load_runner_module()
    seen: dict[str, str] = {}

    def fake_live(product, quota):
        seen.update(
            {
                name: runner.os.environ.get(name, "")
                for name in (
                    "ANYTOOLAI_API_PORT",
                    "ANYTOOLAI_POSTGRES_PORT",
                    "ANYTOOLAI_READY_TIMEOUT",
                )
            }
        )
        return 0

    monkeypatch.setattr(runner, "dev_live_up", fake_live)
    assert (
        runner.main(
            [
                "dev-live-up", "--product", "proposal_ai", "--api-port", "18801",
                "--postgres-port", "15440", "--ready-timeout", "120",
            ]
        )
        == 0
    )
    assert seen == {
        "ANYTOOLAI_API_PORT": "18801",
        "ANYTOOLAI_POSTGRES_PORT": "15440",
        "ANYTOOLAI_READY_TIMEOUT": "120.0",
    }


def test_dev_live_compose_uses_base_dev_and_live_overlays() -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    command = runner._dev_live_compose_command(identity, "up", "-d")
    files = [command[index + 1] for index, part in enumerate(command) if part == "-f"]
    assert files == [
        str(runner.COMPOSE_FILE),
        str(runner.COMPOSE_OVERRIDE_FILE),
        str(runner.COMPOSE_LIVE_FILE),
    ]
    assert str(runner.COMPOSE_LIVE_FILE) not in runner._compose_command(identity, "up")
    assert str(runner.LIVE_ENV_FILE) not in runner._compose_command(identity, "up")


def test_live_env_file_supports_quotes_blank_comments_and_shell_precedence(monkeypatch, tmp_path):
    runner = load_runner_module()
    env_file = tmp_path / ".env.live"
    env_file.write_text(
        "# comment\nOPENAI_API_KEY='file key'\nANYTOOLAI_LLM_HTTPS_PROXY=\n"
        'OTHER="quoted value"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "shell key")
    monkeypatch.setenv("ANYTOOLAI_LLM_HTTPS_PROXY", "")
    monkeypatch.setattr(
        runner.subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0,
            json.dumps({"services": {"env-probe": {"environment": {
                "OPENAI_API_KEY": "shell key", "ANYTOOLAI_LLM_HTTPS_PROXY": "",
                "OTHER": "quoted value",
            }}}}), "",
        ),
    )

    env = runner._resolved_env_file(env_file)

    assert env["OPENAI_API_KEY"] == "shell key"
    assert env["ANYTOOLAI_LLM_HTTPS_PROXY"] == ""
    assert env["OTHER"] == "quoted value"


def test_env_file_resolution_uses_compose_query_timeout(monkeypatch, tmp_path):
    runner = load_runner_module()
    env_file = tmp_path / ".env.live"
    env_file.write_text("REVIEW_PROBE=value\n", encoding="utf-8")
    captured = {}

    def fake_run(command, **kwargs):
        captured["timeout"] = kwargs["timeout"]
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps(
                {"services": {"env-probe": {"environment": {"REVIEW_PROBE": "value"}}}}
            ),
            "",
        )

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    assert runner._resolved_env_file(env_file)["REVIEW_PROBE"] == "value"
    assert captured["timeout"] == runner.COMPOSE_QUERY_TIMEOUT_SECONDS


def test_live_env_file_accepts_export_prefix(monkeypatch, tmp_path):
    runner = load_runner_module()
    env_file = tmp_path / ".env.live"
    env_file.write_text("export REVIEW_PROBE=value\n", encoding="utf-8")
    monkeypatch.delenv("REVIEW_PROBE", raising=False)
    monkeypatch.setattr(
        runner.subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, json.dumps({"services": {"env-probe": {"environment": {
                "REVIEW_PROBE": "value",
            }}}}), "",
        ),
    )

    assert runner._resolved_env_file(env_file)["REVIEW_PROBE"] == "value"


def test_live_env_file_strips_unquoted_inline_comment(monkeypatch, tmp_path):
    runner = load_runner_module()
    env_file = tmp_path / ".env.live"
    env_file.write_text(
        "REVIEW_PROBE=sample # rotated\nQUOTED_PROBE='sample # literal'\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("REVIEW_PROBE", raising=False)
    monkeypatch.delenv("QUOTED_PROBE", raising=False)
    monkeypatch.setattr(
        runner.subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, json.dumps({"services": {"env-probe": {"environment": {
                "REVIEW_PROBE": "sample", "QUOTED_PROBE": "sample # literal",
            }}}}), ""
        ),
    )

    env = runner._resolved_env_file(env_file)
    assert env["REVIEW_PROBE"] == "sample"
    assert env["QUOTED_PROBE"] == "sample # literal"


def test_env_file_accepts_compose_colon_delimiter(monkeypatch, tmp_path):
    runner = load_runner_module()
    env_file = tmp_path / ".env.prod"
    env_file.write_text("ANYTOOLAI_POSTGRES_USER: produser\n", encoding="utf-8")

    def fake_run(command, **kwargs):
        probe = Path(command[command.index("-f") + 1])
        environment = json.loads(probe.read_text(encoding="utf-8"))["services"]["env-probe"][
            "environment"
        ]
        assert "ANYTOOLAI_POSTGRES_USER" in environment
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps(
                {
                    "services": {
                        "env-probe": {
                            "environment": {"ANYTOOLAI_POSTGRES_USER": "produser"}
                        }
                    }
                }
            ),
            "",
        )

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    assert runner._resolved_env_file(env_file)["ANYTOOLAI_POSTGRES_USER"] == "produser"


def test_env_file_uses_compose_interpolation_without_promoting_literals(monkeypatch, tmp_path):
    runner = load_runner_module()
    env_file = tmp_path / ".env.prod"
    env_file.write_text("DB_PASSWORD=secret\nANYTOOLAI_POSTGRES_PASSWORD=${DB_PASSWORD}\n")
    monkeypatch.delenv("ANYTOOLAI_POSTGRES_PASSWORD", raising=False)
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, json.dumps({"services": {"env-probe": {"environment": {
                "DB_PASSWORD": "secret", "ANYTOOLAI_POSTGRES_PASSWORD": "secret",
            }}}}), ""
        ),
    )

    assert runner._resolved_env_file(env_file)["ANYTOOLAI_POSTGRES_PASSWORD"] == "secret"


def test_env_file_preserves_literal_dollar_signs(monkeypatch, tmp_path):
    runner = load_runner_module()
    env_file = tmp_path / ".env.prod"
    env_file.write_text("REVIEW_PROBE='pa$word'\n", encoding="utf-8")
    monkeypatch.delenv("REVIEW_PROBE", raising=False)
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0,
            json.dumps({"services": {"env-probe": {"environment": {
                "REVIEW_PROBE": "pa$$word",
            }}}}), "",
        ),
    )

    assert runner._resolved_env_file(env_file)["REVIEW_PROBE"] == "pa$word"


def test_profile_check_uses_identical_expectations_for_api_and_worker(monkeypatch):
    runner = load_runner_module()
    manifest = {
        "profile_fingerprint": "a" * 64,
        "container_products_root": "/app/products",
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_text_generation_v1",
                "quota_policy_ref": None,
            }
        },
    }
    commands = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: commands.append(list(command)) or 0
    )

    assert (
        runner._run_effective_profile_checks(["docker", "compose", "-f", "live.yml"], manifest, {})
        == 0
    )

    assert len(commands) == 2
    assert "platform-api" in commands[0]
    assert "platform-worker" in commands[1]
    assert (
        commands[0][commands[0].index("python") + 1 :]
        == commands[1][commands[1].index("python") + 1 :]
    )
    assert "proposal_ai=default_text_generation_v1,-" in commands[0]
    assert "client_update_writer" not in " ".join(commands[0] + commands[1])


def test_profile_check_stops_after_api_failure(monkeypatch):
    runner = load_runner_module()
    calls = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: calls.append(list(command)) or 17
    )
    manifest = {
        "profile_fingerprint": "a" * 64,
        "container_products_root": "/app/products",
        "enabled_products": {},
    }

    assert runner._run_effective_profile_checks(["docker", "compose"], manifest, {}) == 17
    assert len(calls) == 1


def test_dev_live_up_rejects_missing_key_before_profile_or_compose(monkeypatch, tmp_path, capsys):
    runner = load_runner_module()
    monkeypatch.setattr(runner, "LIVE_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        runner, "run_with_env", lambda *args: pytest.fail("no subprocess before key")
    )

    assert runner.dev_live_up("proposal_ai", "unmetered") == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_dev_live_redeploy_skips_own_occupied_ports(monkeypatch, tmp_path):
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "LIVE_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("OPENAI_API_KEY", "hidden-key")
    monkeypatch.setattr(runner, "_compose_stack_running", lambda command, env: True)
    monkeypatch.setattr(
        runner, "port_available", lambda port: pytest.fail("own occupied port blocked redeploy")
    )
    monkeypatch.setattr(runner, "_build_deployment_profile", lambda *args: (1, None))
    assert runner.dev_live_up("proposal_ai", "canonical") == 1


def test_dev_live_up_aborts_on_profile_failure_before_compose(monkeypatch, tmp_path, capsys):
    runner = load_runner_module()
    monkeypatch.setattr(runner, "LIVE_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr(runner, "_compose_stack_running", lambda command, env: False)
    calls = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: calls.append(list(command)) or 9
    )

    assert runner.dev_live_up("proposal_ai", "unmetered") == 9
    assert len(calls) == 1
    assert "build-deployment-profile" in calls[0]
    assert "ready" not in capsys.readouterr().out


def test_profile_generation_uses_bootstrapped_managed_python(monkeypatch):
    runner = load_runner_module()
    managed = runner.quick_check_venv_python()
    monkeypatch.setattr(runner.sys, "executable", "C:/plain/python.exe")
    monkeypatch.setattr(runner, "quick_check_venv_ready", lambda candidate: candidate == managed)
    commands = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: commands.append(list(command)) or 9
    )
    assert runner._build_deployment_profile("test-project", ["proposal_ai"], [], {}) == (9, None)
    assert commands[0][0] == str(managed)


def test_profile_generation_uses_a_fresh_bind_source_on_every_attempt(monkeypatch):
    runner = load_runner_module()
    monkeypatch.setattr(runner, "quick_check_venv_ready", lambda candidate: True)
    commands = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: commands.append(list(command)) or 9
    )
    assert runner._build_deployment_profile("test-project", ["proposal_ai"], [], {}) == (9, None)
    assert runner._build_deployment_profile("test-project", ["proposal_ai"], [], {}) == (9, None)
    paths = [command[command.index("--output-dir") + 1] for command in commands]
    assert paths[0] != paths[1]
    assert all(path != str(runner._deployment_profile_dir("test-project")) for path in paths)


def test_failed_deployment_keeps_active_bind_source_for_restart(monkeypatch, tmp_path):
    runner = load_runner_module()
    profile = tmp_path / "freelancer-suite"
    old = tmp_path / (profile.name + "." + "a" * 32)
    new = tmp_path / (profile.name + "." + "b" * 32)
    (old / "products").mkdir(parents=True)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: profile)
    runner._activate_deployment_profile(
        "test-project", {"generated_products_root": str(old / "products")}
    )
    (new / "products").mkdir(parents=True)

    # A failed Compose/readiness step never activates the candidate.
    assert runner._active_deployment_profile_dir("test-project") == old
    assert old.is_dir()
    assert new.is_dir()

    runner._activate_deployment_profile(
        "test-project", {"generated_products_root": str(new / "products")}
    )
    assert runner._active_deployment_profile_dir("test-project") == new
    assert not old.exists()


def test_profile_cleanup_failure_keeps_activated_profile(monkeypatch, tmp_path, capsys):
    runner = load_runner_module()
    profile = tmp_path / "freelancer-suite"
    old = tmp_path / (profile.name + "." + "a" * 32)
    new = tmp_path / (profile.name + "." + "b" * 32)
    (old / "products").mkdir(parents=True)
    (new / "products").mkdir(parents=True)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: profile)
    monkeypatch.setattr(
        runner.shutil, "rmtree", lambda path: (_ for _ in ()).throw(OSError("busy"))
    )

    runner._activate_deployment_profile("test-project", {"generated_products_root": str(new / "products")})

    assert runner._active_deployment_profile_dir("test-project") == new
    assert old.is_dir()
    assert "could not remove previous deployment profile" in capsys.readouterr().err


def _deployment_request_is_blocked(marker: Path, activation_name: str) -> bool:
    from anytoolai_platform_api.main import _deployment_request_is_blocked as gate

    class Url:
        path = "/v1/products/proposal_ai/scenarios/proposal_ai.generate_v1/start"

    class State:
        pass

    class App:
        pass

    class Request:
        method = "POST"
        url = Url()
        app = App()

    Request.app.state = State()
    Request.app.state.settings = type("Settings", (), {})()
    Request.app.state.settings.deployment_activation_name = activation_name
    Request.app.state.settings.deployment_activation_marker = str(marker)
    return gate(Request())


def _assert_other_user_can_match_marker(marker: Path, activation_name: str) -> None:
    module_path = (
        Path(__file__).resolve().parents[1]
        / "apps/platform-api/src/anytoolai_platform_api/deployment_activation.py"
    )
    script = module_path.read_text(encoding="utf-8") + (
        "\nimport sys\n"
        "matched = deployment_marker_matches(Path(sys.argv[1]), sys.argv[2])\n"
        "if not matched:\n"
        "    try:\n"
        "        print(Path(sys.argv[1]).read_text(encoding='utf-8'), file=sys.stderr)\n"
        "    except OSError as exc:\n"
        "        print(f'{exc.__class__.__name__}: {exc}', file=sys.stderr)\n"
        "raise SystemExit(0 if matched else 1)\n"
    )
    interpreter = "/usr/bin/python3"
    if not Path(interpreter).is_file():
        found = shutil.which("python3")
        if found is None:
            pytest.fail("python3 is required to read the activation marker as nobody")
        interpreter = found
    try:
        result = subprocess.run(
            [
                "sudo",
                "-n",
                "-u",
                "nobody",
                "--",
                interpreter,
                "-c",
                script,
                str(marker),
                activation_name,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        pytest.fail(
            "passwordless sudo is required to read the activation marker as nobody: "
            f"{exc}"
        )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits and user switching")
def test_activation_marker_is_readable_by_non_root_api_user(monkeypatch) -> None:
    runner = load_runner_module()
    state = Path(tempfile.mkdtemp(prefix="anytoolai-activation-", dir="/tmp"))
    previous_umask = os.umask(0o077)
    try:
        assert stat.S_IMODE(state.stat().st_mode) == 0o700
        profile = state / "freelancer-suite"
        selected = state / (profile.name + "." + "a" * 32)
        (selected / "products").mkdir(parents=True)
        monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: profile)
        runner._activate_deployment_profile(
            "test-project",
            {"generated_products_root": str(selected / "products")},
        )
        marker = state / "active-profile"
        assert stat.S_IMODE(state.stat().st_mode) == runner.ACTIVATION_STATE_DIRECTORY_MODE
        assert stat.S_IMODE(marker.stat().st_mode) == runner.ACTIVATION_MARKER_FILE_MODE
        _assert_other_user_can_match_marker(marker, selected.name)
        assert _deployment_request_is_blocked(marker, selected.name) is False
        assert _deployment_request_is_blocked(marker, profile.name + "." + "b" * 32) is True
    finally:
        os.umask(previous_umask)
        shutil.rmtree(state)


def test_dev_live_up_checks_both_mounted_profiles_before_ready(monkeypatch, tmp_path, capsys):
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "LIVE_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("OPENAI_API_KEY", "hidden-key")
    monkeypatch.setattr(runner, "_compose_stack_running", lambda command, env: False)
    monkeypatch.delenv("ANYTOOLAI_LLM_HTTPS_PROXY", raising=False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: True)
    manifest = {
        "generated_products_root": str(tmp_path / "products"),
        "container_products_root": "/app/products",
        "profile_fingerprint": "a" * 64,
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_text_generation_v1",
                "quota_policy_ref": None,
            }
        },
    }
    monkeypatch.setattr(runner, "_build_deployment_profile", lambda *args: (0, manifest))
    monkeypatch.setattr(runner, "_check_source_fingerprint", lambda manifest, env: 0)
    monkeypatch.setattr(
        runner, "_activate_deployment_profile", lambda project, manifest, **kwargs: None
    )
    calls = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: calls.append((list(command), dict(env))) or 0,
    )

    assert runner.dev_live_up("proposal_ai", "unmetered") == 0

    assert len(calls) == 3  # compose up, API check, worker check
    assert "--build" in calls[0][0]
    assert calls[0][0].index("--build") < calls[0][0].index("--force-recreate")
    assert "--force-recreate" in calls[0][0]
    assert calls[0][1]["ANYTOOLAI_DEPLOYMENT_PRODUCTS_ROOT"] == str(tmp_path / "products")
    assert calls[0][1]["ANYTOOLAI_DEPLOYMENT_PROFILE_FINGERPRINT"] == "a" * 64
    assert calls[0][1]["ANYTOOLAI_ENABLED_PRODUCT_IDS"] == "proposal_ai"
    assert calls[0][1]["ANYTOOLAI_UNMETERED_PRODUCT_IDS"] == "proposal_ai"
    assert calls[0][1]["ANYTOOLAI_LLM_HTTPS_PROXY"] == ""
    assert "platform-api" in calls[1][0]
    assert "platform-worker" in calls[2][0]
    output = capsys.readouterr().out
    assert "provider=default_text_generation_v1 quota=unmetered" in output
    assert "ready" in output
    assert "hidden-key" not in output


def test_dev_live_up_worker_profile_failure_never_reports_ready(monkeypatch, tmp_path, capsys):
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: tmp_path / "profile")
    monkeypatch.setattr(runner, "LIVE_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("OPENAI_API_KEY", "hidden-key")
    monkeypatch.setattr(runner, "_compose_stack_running", lambda command, env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: True)
    manifest = {
        "generated_products_root": str(tmp_path / "products"),
        "container_products_root": "/app/products",
        "profile_fingerprint": "a" * 64,
        "enabled_products": {},
    }
    monkeypatch.setattr(runner, "_build_deployment_profile", lambda *args: (0, manifest))
    monkeypatch.setattr(runner, "_check_source_fingerprint", lambda manifest, env: 0)
    calls = []

    def run(command, env):
        calls.append(list(command))
        return 7 if len(calls) == 3 else 0

    monkeypatch.setattr(runner, "run_with_env", run)

    assert runner.dev_live_up("proposal_ai", "unmetered") == 7
    assert len(calls) == 4
    assert calls[-1][-2:] == ["down", "--remove-orphans"]
    assert "ready" not in capsys.readouterr().out


@pytest.mark.parametrize("failed_step", ["up", "source", "health"])
def test_dev_live_up_stops_failed_candidate(monkeypatch, tmp_path, failed_step):
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    marker = tmp_path / "active-profile"
    marker.write_text("previous-live-profile\n")
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: tmp_path / "profile")
    monkeypatch.setattr(runner, "LIVE_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("OPENAI_API_KEY", "hidden-key")
    monkeypatch.setattr(runner, "_compose_stack_running", lambda command, env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: failed_step != "health")
    manifest = {
        "generated_products_root": str(tmp_path / "products"),
        "profile_fingerprint": "a" * 64,
        "enabled_products": {"proposal_ai": {"provider_policy_ref": "default_text_generation_v1", "quota_policy_ref": None}},
    }
    monkeypatch.setattr(runner, "_build_deployment_profile", lambda *args: (0, manifest))
    monkeypatch.setattr(
        runner, "_check_source_fingerprint", lambda manifest, env: 7 if failed_step == "source" else 0
    )
    monkeypatch.setattr(
        runner,
        "_activate_deployment_profile",
        lambda *args, **kwargs: pytest.fail("failed candidate activated"),
    )
    calls = []

    def run(command, env, **kwargs):
        calls.append(list(command))
        return 7 if failed_step == "up" and "up" in command else 0

    monkeypatch.setattr(runner, "run_with_env", run)

    assert runner.dev_live_up("proposal_ai", "unmetered") != 0
    assert calls[-1][-2:] == ["down", "--remove-orphans"]
    assert not marker.exists()


@pytest.mark.parametrize("failure", [OSError("marker write failed"), ValueError("invalid profile")])
def test_dev_live_up_reports_activation_failure_and_stops_candidate(
    monkeypatch, tmp_path, capsys, failure
):
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: tmp_path / "profile")
    monkeypatch.setattr(runner, "LIVE_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("OPENAI_API_KEY", "hidden-key")
    monkeypatch.setattr(runner, "_compose_stack_running", lambda command, env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: True)
    monkeypatch.setattr(
        runner,
        "_build_deployment_profile",
        lambda *args: (0, {"generated_products_root": str(tmp_path / "products"), "profile_fingerprint": "a" * 64}),
    )
    monkeypatch.setattr(runner, "_check_source_fingerprint", lambda manifest, env: 0)
    monkeypatch.setattr(runner, "_run_effective_profile_checks", lambda *args: 0)
    monkeypatch.setattr(
        runner,
        "_activate_deployment_profile",
        lambda *args, **kwargs: (_ for _ in ()).throw(failure),
    )
    calls = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: calls.append(list(command)) or 0
    )

    assert runner.dev_live_up("proposal_ai", "unmetered") == 1
    assert calls[-1][-2:] == ["down", "--remove-orphans"]
    output = capsys.readouterr()
    assert "LIVE005" in output.err
    assert "ready" not in output.out


def test_dev_live_up_keeps_stack_when_cleanup_is_interrupted_after_commit(
    monkeypatch, tmp_path: Path
) -> None:
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    profile = tmp_path / "freelancer-suite"
    old = tmp_path / (profile.name + "." + "a" * 32)
    new = tmp_path / (profile.name + "." + "b" * 32)
    (old / "products").mkdir(parents=True)
    (new / "products").mkdir(parents=True)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: profile)
    monkeypatch.setattr(runner, "LIVE_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("OPENAI_API_KEY", "hidden-key")
    monkeypatch.setattr(runner, "_compose_stack_running", lambda command, env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: True)
    manifest = {
        "generated_products_root": str(new / "products"),
        "container_products_root": "/app/products",
        "profile_fingerprint": "a" * 64,
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_text_generation_v1",
                "quota_policy_ref": None,
            }
        },
    }
    monkeypatch.setattr(runner, "_build_deployment_profile", lambda *args: (0, manifest))
    monkeypatch.setattr(runner, "_check_source_fingerprint", lambda manifest, env: 0)
    monkeypatch.setattr(runner, "_run_effective_profile_checks", lambda *args: 0)
    calls: list[list[str]] = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env, **kwargs: calls.append(list(command)) or 0
    )
    monkeypatch.setattr(
        runner.shutil, "rmtree", lambda path: (_ for _ in ()).throw(KeyboardInterrupt())
    )

    with pytest.raises(KeyboardInterrupt):
        runner.dev_live_up("proposal_ai", "unmetered")

    assert all(command[-2:] != ["down", "--remove-orphans"] for command in calls)
    assert (tmp_path / "active-profile").read_text(encoding="utf-8").strip() == new.name


def test_dev_web_uses_derived_api_url(monkeypatch):
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    captured = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env: captured.append((list(command), dict(env))) or 0,
    )

    assert runner.dev_web() == 0
    assert captured[0][0] == ["pnpm", "--filter", "@anytoolai/web-mirror", "dev"]
    assert captured[0][1]["PLATFORM_API_BASE_URL"] == identity.api_url


def test_dev_web_uses_active_live_product_selection(monkeypatch, tmp_path):
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    profile = tmp_path / "freelancer-suite"
    selected = tmp_path / (profile.name + "." + "a" * 32)
    selected.mkdir()
    (tmp_path / "active-profile").write_text(selected.name + "\n")
    (selected / "manifest.json").write_text(
        json.dumps({"enabled_products": {"proposal_ai": {}}}), encoding="utf-8"
    )
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: profile)
    captured = []
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: captured.append(dict(env)) or 0
    )

    assert runner.dev_web() == 0
    assert captured[0]["NEXT_PUBLIC_ANYTOOLAI_ENABLED_PRODUCT_IDS"] == "proposal_ai"


def test_dev_down_clears_active_live_selection(monkeypatch, tmp_path):
    runner = load_runner_module()
    identity = runner.RuntimeIdentity("12345678", "anytoolai-12345678", 15555, 18123)
    profile = tmp_path / "freelancer-suite"
    marker = tmp_path / "active-profile"
    marker.write_text("previous-live-profile\n")
    monkeypatch.setattr(runner, "runtime_identity", lambda: identity)
    monkeypatch.setattr(runner, "_deployment_profile_dir", lambda project: profile)
    monkeypatch.setattr(runner, "run_with_env", lambda command, env, **kwargs: 0)

    assert runner.dev_down() == 0
    assert not marker.exists()


ATOM_LAB_DEPLOYMENT_VALUES = {
    "ANYTOOLAI_POSTGRES_USER": "lab-user",
    "ANYTOOLAI_POSTGRES_PASSWORD": "lab-password",
    "ANYTOOLAI_POSTGRES_DB": "lab-db",
    "ANYTOOLAI_ATOM_LAB_ACCESS_CODE": "lab-access",
    "ANYTOOLAI_LIVE_CANARY_TOKEN": "server-live-token",
    "OPENAI_API_KEY": "provider-key",
    "ANYTOOLAI_ATOM_LAB_INTERNAL_URL": "https://atom-lab.internal.example",
    "ANYTOOLAI_ATOM_LAB_WORKER_MEMORY_LIMIT": "768M",
    "ANYTOOLAI_ATOM_LAB_API_PORT": "18468",
    "ANYTOOLAI_ATOM_LAB_POSTGRES_PORT": "15468",
}


@pytest.mark.parametrize(
    "missing_name",
    [
        "ANYTOOLAI_POSTGRES_PASSWORD",
        "ANYTOOLAI_ATOM_LAB_ACCESS_CODE",
        "ANYTOOLAI_LIVE_CANARY_TOKEN",
        "OPENAI_API_KEY",
        "ANYTOOLAI_ATOM_LAB_INTERNAL_URL",
        "ANYTOOLAI_ATOM_LAB_WORKER_MEMORY_LIMIT",
    ],
)
def test_atom_lab_deployment_rejects_missing_required_values(monkeypatch, missing_name) -> None:
    runner = load_runner_module()
    values = ATOM_LAB_DEPLOYMENT_VALUES | {missing_name: ""}
    monkeypatch.setattr(runner, "_resolved_env_file", lambda path: values)

    with pytest.raises(ValueError, match=missing_name):
        runner._atom_lab_deployment_inputs()


@pytest.mark.parametrize(
    "url",
    [
        "http://atom-lab.internal.example",
        "https://user@atom-lab.internal.example",
        "https://atom-lab.internal.example/path",
    ],
)
def test_atom_lab_deployment_requires_plain_https_origin(monkeypatch, url) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: ATOM_LAB_DEPLOYMENT_VALUES | {"ANYTOOLAI_ATOM_LAB_INTERNAL_URL": url},
    )

    with pytest.raises(ValueError, match="HTTPS origin"):
        runner._atom_lab_deployment_inputs()


def test_atom_lab_deployment_rejects_unknown_vps_135_selector(monkeypatch) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: ATOM_LAB_DEPLOYMENT_VALUES | {"ANYTOOLAI_VPS_135_NETWORKS": "yes"},
    )

    with pytest.raises(ValueError, match="ANYTOOLAI_VPS_135_NETWORKS"):
        runner._atom_lab_deployment_inputs()


@pytest.mark.parametrize(
    ("timeout_name", "timeout_value"),
    [
        ("ANYTOOLAI_READY_TIMEOUT", "inf"),
        ("ANYTOOLAI_READY_TIMEOUT", "nan"),
        ("ANYTOOLAI_SMOKE_TIMEOUT", "inf"),
        ("ANYTOOLAI_SMOKE_TIMEOUT", "nan"),
        ("ANYTOOLAI_ATOM_LAB_QUIESCE_TIMEOUT", "inf"),
        ("ANYTOOLAI_ATOM_LAB_QUIESCE_TIMEOUT", "nan"),
    ],
)
def test_atom_lab_deployment_rejects_non_finite_timeouts(
    monkeypatch, timeout_name, timeout_value
) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: ATOM_LAB_DEPLOYMENT_VALUES | {timeout_name: timeout_value},
    )

    with pytest.raises(ValueError, match=f"{timeout_name} must be a positive, finite number"):
        runner._atom_lab_deployment_inputs()


@pytest.mark.parametrize(
    ("secret_name", "reused_value"),
    [
        ("ANYTOOLAI_LIVE_CANARY_TOKEN", "lab-access"),
        ("OPENAI_API_KEY", "lab-access"),
        ("OPENAI_API_KEY", "server-live-token"),
        ("ANYTOOLAI_POSTGRES_PASSWORD", "lab-access"),
        ("ANYTOOLAI_DEMO_ACCESS_CODE", "lab-access"),
    ],
)
def test_atom_lab_deployment_keeps_trust_domain_secrets_unique(
    monkeypatch, secret_name, reused_value
) -> None:
    runner = load_runner_module()
    monkeypatch.setattr(
        runner,
        "_resolved_env_file",
        lambda path: ATOM_LAB_DEPLOYMENT_VALUES
        | {secret_name: reused_value},
    )

    with pytest.raises(ValueError, match="different trust domains must be unique"):
        runner._atom_lab_deployment_inputs()


def test_atom_lab_compose_mode_uses_only_base_and_internal_overlay(monkeypatch, tmp_path) -> None:
    runner = load_runner_module()
    env_file = tmp_path / ".env.atom-lab"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(runner, "ATOM_LAB_ENV_FILE", env_file)

    command = runner._atom_lab_compose_command("ps")

    assert command[:5] == [
        "docker",
        "compose",
        "--project-name",
        "anytoolai-atom-lab",
        "--env-file",
    ]
    compose_files = [command[index + 1] for index, value in enumerate(command) if value == "-f"]
    assert compose_files == [str(runner.COMPOSE_FILE), str(runner.COMPOSE_ATOM_LAB_FILE)]
    assert str(runner.COMPOSE_PROD_FILE) not in command
    assert str(runner.COMPOSE_LIVE_FILE) not in command


@pytest.mark.parametrize(
    ("network_selector", "page_path"), [("", "/atom-lab"), ("1", "/tools/atom-lab")]
)
def test_atom_lab_ready_checks_assets_auth_catalog_and_worker(
    monkeypatch, capsys, network_selector, page_path
) -> None:
    runner = load_runner_module()
    origin = "https://atom-lab.internal.example"
    inputs = runner.AtomLabDeploymentInputs(
        ATOM_LAB_DEPLOYMENT_VALUES | {"ANYTOOLAI_VPS_135_NETWORKS": network_selector},
        18468,
        15468,
        origin,
    )
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: True)

    request = partial(
        _atom_lab_http_response, denial_body=b'{"error": {"code": "atom_lab_access_denied"}}'
    )

    monkeypatch.setattr(runner, "_atom_lab_request", request)

    def worker_check(command, **_kwargs):
        assert (str(runner.COMPOSE_ATOM_LAB_VPS_135_FILE) in command) == bool(network_selector)
        assert str(runner.COMPOSE_VPS_135_FILE) not in command
        return subprocess.CompletedProcess(command, 0, "container-id\n", "")

    monkeypatch.setattr(runner.subprocess, "run", worker_check)

    assert runner._atom_lab_ready(inputs) == 0
    assert f"Internal URL: {origin}{page_path}" in capsys.readouterr().out


@pytest.mark.parametrize("denial_body", [b"[]", b'{"error": []}'])
def test_atom_lab_ready_rejects_malformed_denial_envelope(
    monkeypatch, capsys, denial_body
) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: True)

    request = partial(_atom_lab_http_response, denial_body=denial_body)

    monkeypatch.setattr(runner, "_atom_lab_request", request)
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("malformed auth response reached worker check"),
    )

    assert runner._atom_lab_ready(inputs, announce=False) == 1
    assert "LAB004: Atom Lab readiness failed" in capsys.readouterr().err


def test_atom_lab_quiesce_drains_jobs_before_stopping_worker(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    counts = iter([2, 0])
    commands = []
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "_atom_lab_stack_running", lambda inputs: True)
    monkeypatch.setattr(
        runner, "_atom_lab_nonterminal_job_count", lambda inputs: next(counts)
    )
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, **kwargs: commands.append(list(command)) or 0,
    )

    assert runner.atom_lab_quiesce() == 0
    assert commands[0][-2:] == ["stop", "platform-api"]
    assert commands[1][-2:] == ["stop", "platform-worker"]
    assert "PostgreSQL remains running" in capsys.readouterr().out


def test_atom_lab_quiesce_counts_created_and_running_jobs_from_entire_queue(monkeypatch) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    captured = {}

    def run(command, **kwargs):
        captured["command"] = list(command)
        return subprocess.CompletedProcess(command, 0, "0\n", "")

    monkeypatch.setattr(runner.subprocess, "run", run)

    assert runner._atom_lab_nonterminal_job_count(inputs) == 0
    command = captured["command"]
    assert "platform.jobs" in command[-1]
    assert "platform.atom_lab_runs" not in command[-1]
    assert "'created', 'running'" in command[-1]


def test_atom_lab_quiesce_non_lab_job_timeout_keeps_worker_running_and_blocks_backup(
    monkeypatch, capsys
) -> None:
    runner = load_runner_module()
    values = dict(ATOM_LAB_DEPLOYMENT_VALUES) | {
        "ANYTOOLAI_ATOM_LAB_QUIESCE_TIMEOUT": "1"
    }
    inputs = runner.AtomLabDeploymentInputs(
        values, 18468, 15468, "https://atom-lab.internal.example"
    )
    commands = []
    clock = iter([0.0, 2.0])
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "_atom_lab_stack_running", lambda inputs: True)
    # The unscoped jobs-table query means this count can be an ordinary runtime job with no
    # platform.atom_lab_runs row; quiesce must still keep the shared worker alive to drain it.
    monkeypatch.setattr(runner, "_atom_lab_nonterminal_job_count", lambda inputs: 1)
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, **kwargs: commands.append(list(command)) or 0,
    )

    assert runner.atom_lab_quiesce() == 1
    assert [command[-1] for command in commands] == ["platform-api"]
    assert "no backup may be taken" in capsys.readouterr().err


def test_atom_lab_resume_starts_api_and_worker_then_requires_readiness(monkeypatch) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    commands = []
    readiness = []
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "_atom_lab_stack_running", lambda inputs: True)
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, **kwargs: commands.append(list(command)) or 0,
    )
    monkeypatch.setattr(
        runner,
        "_atom_lab_ready",
        lambda ready_inputs: readiness.append(ready_inputs) or 0,
    )

    assert runner.atom_lab_resume() == 0
    assert commands[0][-3:] == ["start", "platform-api", "platform-worker"]
    assert readiness == [inputs]


def test_atom_lab_failed_up_cleanup_can_bootstrap_only_recovery_postgres(
    monkeypatch,
) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    commands = []
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "_atom_lab_stack_running", lambda inputs: False)
    monkeypatch.setattr(runner, "_check_ports_available", lambda *args: True)
    monkeypatch.setattr(runner, "_atom_lab_existing_services", lambda inputs: frozenset())

    def run(command, env, **kwargs):
        commands.append(list(command))
        return 17 if len(commands) == 1 else 0

    monkeypatch.setattr(runner, "run_with_env", run)

    assert runner.atom_lab_up() == 17
    assert commands[1][-2:] == ["down", "--remove-orphans"]
    assert runner.atom_lab_recovery_postgres_up() == 0
    recovery_command = commands[2]
    assert recovery_command[-6:] == [
        "up",
        "-d",
        "--wait",
        "--wait-timeout",
        "90",
        "postgres",
    ]
    assert recovery_command[-1] == "postgres"
    assert "migrate" not in recovery_command
    assert "platform-api" not in recovery_command
    assert "platform-worker" not in recovery_command


def test_atom_lab_recovery_postgres_refuses_application_containers_in_any_state(
    monkeypatch, capsys
) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(
        runner,
        "_atom_lab_existing_services",
        lambda inputs: frozenset({"postgres", "platform-api", "platform-worker"}),
    )
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda *args, **kwargs: pytest.fail("unsafe recovery preflight mutated Compose"),
    )

    assert runner.atom_lab_recovery_postgres_up() == 1
    assert "LAB012" in capsys.readouterr().err


def test_atom_lab_existing_services_uses_compose_all_service_names(monkeypatch) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    captured = {}

    def run(command, **kwargs):
        captured["command"] = list(command)
        return subprocess.CompletedProcess(command, 0, "postgres\nplatform-api\n", "")

    monkeypatch.setattr(runner.subprocess, "run", run)

    assert runner._atom_lab_existing_services(inputs) == frozenset(
        {"postgres", "platform-api"}
    )
    assert captured["command"][-3:] == ["ps", "--all", "--services"]


def _prod_maintenance_runner(monkeypatch, tmp_path, values=PROD_LIVE_VALUES):
    runner = load_runner_module()
    inputs = runner.DeploymentInputs(("proposal_ai",), frozenset(), dict(values))
    commands = []
    monkeypatch.setattr(
        runner, "_prod_deployment_lock_path", lambda: tmp_path / "prod-deployment.lock"
    )
    monkeypatch.setattr(runner, "_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "_prod_stack_running", lambda: True)
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, **kwargs: commands.append(list(command)) or 0,
    )
    return runner, commands


def test_prod_quiesce_drains_jobs_with_base_and_prod_compose_only(
    monkeypatch, tmp_path, capsys
) -> None:
    runner, commands = _prod_maintenance_runner(monkeypatch, tmp_path)
    counts = iter([3, 0])
    monkeypatch.setattr(runner, "_nonterminal_job_count", lambda command, env: next(counts))

    assert runner.prod_quiesce() == 0
    assert [command[-2:] for command in commands] == [
        ["stop", "platform-api"],
        ["stop", "platform-worker"],
    ]
    for command in commands:
        assert command[command.index("--project-name") + 1] == "anytoolai-prod"
        assert str(runner.COMPOSE_PROD_FILE) in command
        assert str(runner.COMPOSE_LIVE_FILE) not in command
    assert "PostgreSQL remains running" in capsys.readouterr().out


@pytest.mark.parametrize(("queue", "worker_ids", "start_result", "expected"), [
    ([2, 1, 0], ["old-worker"], 0, 0),
    ([0], [], 0, 0),
    ([1], [], 0, 1),
    ([1], ["old-worker"], 1, 1),
])
def test_prod_rollout_drains_with_existing_worker(
    monkeypatch, tmp_path, queue, worker_ids, start_result, expected,
):
    runner, commands = _prod_maintenance_runner(monkeypatch, tmp_path)
    counts = iter(queue)
    monkeypatch.setattr(runner, "_nonterminal_job_count", lambda command, env: next(counts))
    monkeypatch.setattr(runner, "_prod_compose_command", lambda: ["docker", "compose"])

    def find_worker(command, **kwargs):
        assert queue[0]
        assert command == ["docker", "compose", "ps", "--all", "--quiet", "platform-worker"]
        return subprocess.CompletedProcess(command, 0, "\n".join(worker_ids), "")

    def run(command, env, **kwargs):
        commands.append(list(command))
        return start_result if command[:2] == ["docker", "start"] else 0

    monkeypatch.setattr(runner.subprocess, "run", find_worker)
    monkeypatch.setattr(runner, "run_with_env", run)
    assert runner._prod_quiesce_locked(resume_worker=True) == expected
    expected_commands = [["docker", "compose", "stop", "platform-api"]]
    if queue[0] and worker_ids:
        expected_commands.append(["docker", "start", "old-worker"])
    if expected == 0:
        expected_commands.append(["docker", "compose", "stop", "platform-worker"])
    assert commands == expected_commands


def test_prod_quiesce_query_error_keeps_worker_running_and_fails_closed(
    monkeypatch, tmp_path, capsys
) -> None:
    runner, commands = _prod_maintenance_runner(monkeypatch, tmp_path)

    def failing_count(command, env):
        raise RuntimeError("could not inspect non-terminal deployment jobs")

    monkeypatch.setattr(runner, "_nonterminal_job_count", failing_count)

    assert runner.prod_quiesce() == 1
    assert [command[-1] for command in commands] == ["platform-api"]
    assert "PROD008: could not verify the deployment queue" in capsys.readouterr().err


def test_prod_quiesce_timeout_keeps_worker_running_and_blocks_backup(
    monkeypatch, tmp_path, capsys
) -> None:
    runner, commands = _prod_maintenance_runner(
        monkeypatch, tmp_path, PROD_LIVE_VALUES | {"ANYTOOLAI_PROD_QUIESCE_TIMEOUT": "1"}
    )
    clock = iter([0.0, 2.0])
    monkeypatch.setattr(runner, "_nonterminal_job_count", lambda command, env: 1)
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(clock))

    assert runner.prod_quiesce() == 1
    assert [command[-1] for command in commands] == ["platform-api"]
    assert "no backup may be taken" in capsys.readouterr().err


@pytest.mark.parametrize("timeout_value", ["inf", "nan", "0"])
def test_prod_quiesce_rejects_invalid_timeout_before_compose(
    monkeypatch, tmp_path, capsys, timeout_value
) -> None:
    runner, commands = _prod_maintenance_runner(
        monkeypatch,
        tmp_path,
        PROD_LIVE_VALUES | {"ANYTOOLAI_PROD_QUIESCE_TIMEOUT": timeout_value},
    )

    assert runner.prod_quiesce() == 2
    assert commands == []
    assert "ANYTOOLAI_PROD_QUIESCE_TIMEOUT must be a positive, finite number" in (
        capsys.readouterr().err
    )


def test_prod_recovery_postgres_up_waits_for_postgres_only(
    monkeypatch, tmp_path, capsys
) -> None:
    runner, commands = _prod_maintenance_runner(monkeypatch, tmp_path)
    monkeypatch.setattr(runner, "_existing_services", lambda command, env: frozenset())

    assert runner.prod_recovery_postgres_up() == 0
    (command,) = commands
    assert command[-6:] == ["up", "-d", "--wait", "--wait-timeout", "90", "postgres"]
    assert command[command.index("--project-name") + 1] == "anytoolai-prod"
    assert str(runner.COMPOSE_LIVE_FILE) not in command
    assert "migrate, API, and worker remain stopped" in capsys.readouterr().out


def test_prod_recovery_postgres_up_refuses_application_containers(
    monkeypatch, tmp_path, capsys
) -> None:
    runner, commands = _prod_maintenance_runner(monkeypatch, tmp_path)
    monkeypatch.setattr(
        runner,
        "_existing_services",
        lambda command, env: frozenset({"postgres", "platform-worker"}),
    )

    assert runner.prod_recovery_postgres_up() == 1
    assert commands == []
    assert "PROD009" in capsys.readouterr().err


def test_atom_lab_runbook_orders_recovery_bootstrap_and_protects_secrets() -> None:
    runner = load_runner_module()
    runbook = (runner.ROOT / "infra" / "deployment" / "README.md").read_text(
        encoding="utf-8"
    )

    assert (
        "install -m 600 infra/compose/.env.atom-lab.example infra/compose/.env.atom-lab"
        in runbook
    )
    assert "`docker-compose.prod.yml` and `docker-compose.atom-lab.yml`" in runbook
    assert "`make prod-up` or `make atom-lab-up`" in runbook
    assert runbook.index("umask 077") < runbook.index("pg_dump -U")
    assert "atom-lab-resume" in runbook
    rotation = runbook[
        runbook.index("#### Shared data and access-code rotation") : runbook.index(
            "#### Catalog and limits troubleshooting"
        )
    ]
    quiesce_rotation = rotation.index("atom-lab-quiesce")
    replace_code = rotation.index("replace `ANYTOOLAI_ATOM_LAB_ACCESS_CODE`")
    down_rotation = rotation.index("atom-lab-down", replace_code)
    up_rotation = rotation.index("atom-lab-up", down_rotation)
    ready_rotation = rotation.index("atom-lab-ready", up_rotation)
    denied_rotation = rotation.index("401 atom_lab_access_denied", ready_rotation)
    reopen_rotation = rotation.index("reopen ingress", denied_rotation)
    assert (
        quiesce_rotation
        < replace_code
        < down_rotation
        < up_rotation
        < ready_rotation
        < denied_rotation
        < reopen_rotation
    )
    assert "hold exclusive maintenance" in runbook
    assert "ownership from before quiesce" in runbook
    assert "No other shell, automation, or operator" in runbook
    incompatible = runbook.index("incompatible-schema rollback from a running deployment")
    quiesce = runbook.index("atom-lab-quiesce", incompatible)
    first_down = runbook.index("atom-lab-down", quiesce)
    recovery = runbook.index("atom-lab-recovery-postgres-up", first_down)
    createdb = runbook.index("createdb -U", recovery)
    restore = runbook.index("pg_restore -U", createdb)
    down = runbook.index("atom-lab-down", restore)
    assert quiesce < first_down < recovery < createdb < restore < down
    checkout = runbook.index("check out the prior reviewed revision", down)
    assert down < checkout


def test_atom_lab_smoke_uses_distinct_managed_environment_error_code(
    monkeypatch, capsys
) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "quick_check_venv_ready", lambda path: False)

    assert runner.atom_lab_smoke() == 2
    error = capsys.readouterr().err
    assert "LAB013" in error
    assert "LAB006" not in error


def test_deployment_env_templates_keep_proxy_contracts_separate() -> None:
    runner = load_runner_module()
    prod_template = (runner.ROOT / "infra" / "compose" / ".env.example").read_text(
        encoding="utf-8"
    )
    atom_lab_template = (
        runner.ROOT / "infra" / "compose" / ".env.atom-lab.example"
    ).read_text(encoding="utf-8")

    assert "ANYTOOLAI_LLM_HTTPS_PROXY=http://proxy-host:3128\n" in prod_template
    assert "ANYTOOLAI_LLM_HTTPS_PROXY=\n" in atom_lab_template
    assert "ANYTOOLAI_ATOM_LAB_INTERNAL_URL=\n" in atom_lab_template
    assert "proxy-host" not in atom_lab_template
    assert "atom-lab.internal.example" not in atom_lab_template


def test_atom_lab_up_refuses_to_replace_running_stack(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "_atom_lab_stack_running", lambda inputs: True)
    monkeypatch.setattr(
        runner,
        "_check_ports_available",
        lambda *args: pytest.fail("running-stack refusal reached port preflight"),
    )
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda *args, **kwargs: pytest.fail("running-stack refusal reached Compose mutation"),
    )

    assert runner.atom_lab_up() == 1
    assert "LAB006: refusing to replace a running Atom Lab stack" in capsys.readouterr().err


def test_atom_lab_up_fails_closed_when_compose_stack_probe_fails(
    monkeypatch, capsys
) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    real_run = runner.subprocess.run

    def failed_compose(command, **kwargs):
        if command[0] == "powershell.exe":
            return real_run(command, **kwargs)
        return subprocess.CompletedProcess(command, 1, "", "daemon unavailable")

    monkeypatch.setattr(runner.subprocess, "run", failed_compose)
    monkeypatch.setattr(
        runner,
        "_check_ports_available",
        lambda *args: pytest.fail("failed stack probe reached port preflight"),
    )
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda *args, **kwargs: pytest.fail("failed stack probe mutated Compose"),
    )

    assert runner.atom_lab_up() == 1
    error = capsys.readouterr().err
    assert "LAB002: Docker Compose preflight failed" in error
    assert "daemon unavailable" in error


@pytest.mark.parametrize("network_selector", ["", "1"])
def test_atom_lab_up_uses_the_selected_network_overlay(
    monkeypatch, tmp_path, network_selector
) -> None:
    runner = load_runner_module()
    env_file = tmp_path / ".env.atom-lab"
    env_file.touch()
    monkeypatch.setattr(runner, "ATOM_LAB_ENV_FILE", env_file)

    def resolved_env(path):
        assert path == env_file
        return ATOM_LAB_DEPLOYMENT_VALUES | {"ANYTOOLAI_VPS_135_NETWORKS": network_selector}

    monkeypatch.setattr(runner, "_resolved_env_file", resolved_env)
    monkeypatch.setattr(runner, "_atom_lab_stack_running", lambda inputs: False)
    monkeypatch.setattr(runner, "_check_ports_available", lambda *args: True)
    monkeypatch.setattr(runner, "_atom_lab_ready", lambda *args, **kwargs: 0)
    commands = []
    monkeypatch.setattr(runner, "run_with_env", lambda command, env: commands.append(command) or 0)

    assert runner._atom_lab_up_locked() == 0
    (command,) = commands
    assert "up" in command
    compose_files = [command[index + 1] for index, arg in enumerate(command) if arg == "-f"]
    expected = [runner.COMPOSE_FILE, runner.COMPOSE_ATOM_LAB_FILE]
    if network_selector == "1":
        expected.append(runner.COMPOSE_ATOM_LAB_VPS_135_FILE)
    assert compose_files == [str(path) for path in expected]


def test_atom_lab_up_reports_failed_candidate_cleanup(monkeypatch, capsys) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "_atom_lab_stack_running", lambda inputs: False)
    monkeypatch.setattr(runner, "_check_ports_available", lambda *args: True)
    calls = []

    def run(command, env, **kwargs):
        calls.append(list(command))
        return 17 if "up" in command else 23

    monkeypatch.setattr(runner, "run_with_env", run)

    assert runner.atom_lab_up() == 17
    assert "up" in calls[0]
    assert calls[1][-2:] == ["down", "--remove-orphans"]
    assert "LAB009: failed Atom Lab candidate could not be stopped" in capsys.readouterr().err


@pytest.mark.parametrize(
    "command_name",
    [
        "atom_lab_up",
        "atom_lab_quiesce",
        "atom_lab_resume",
        "atom_lab_recovery_postgres_up",
        "atom_lab_down",
        "atom_lab_smoke",
    ],
)
def test_atom_lab_mutations_refuse_concurrent_operation(
    monkeypatch, tmp_path, capsys, command_name
) -> None:
    runner = load_runner_module()
    lock_path = tmp_path / "atom-lab-deployment.lock"
    monkeypatch.setattr(runner, "_atom_lab_deployment_lock_path", lambda: lock_path)
    monkeypatch.setattr(
        runner,
        "_atom_lab_deployment_inputs",
        lambda: pytest.fail("concurrent Atom Lab operation reached deployment preflight"),
    )
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda *args, **kwargs: pytest.fail("concurrent Atom Lab operation mutated Compose"),
    )

    with runner._atom_lab_deployment_lock():
        assert getattr(runner, command_name)() == 1

    output = capsys.readouterr()
    assert "LAB008" in output.err
    assert "another Atom Lab lifecycle operation is already running" in output.err


def test_atom_lab_smoke_reuses_live_canary_and_compares_history_after_restart(monkeypatch) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    monkeypatch.setattr(runner, "_atom_lab_deployment_inputs", lambda: inputs)
    monkeypatch.setattr(runner, "quick_check_venv_ready", lambda path: True)
    monkeypatch.setattr(runner, "_atom_lab_ready", lambda inputs, announce=False: 0)
    lifecycle = []
    monkeypatch.setattr(
        runner, "_atom_lab_quiesce_locked", lambda: lifecycle.append("quiesce") or 0
    )
    monkeypatch.setattr(
        runner, "_atom_lab_resume_locked", lambda: lifecycle.append("resume") or 0
    )
    expected_run_ids = tuple(f"run-{index}" for index in range(1, 12))
    monkeypatch.setattr(
        runner, "_atom_lab_canary_run_ids", lambda path: expected_run_ids
    )
    verified = []
    monkeypatch.setattr(
        runner,
        "_atom_lab_invalid_terminal_history_run_ids",
        lambda inputs, run_ids: verified.append(tuple(run_ids)) or (),
    )
    calls = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, **kwargs: calls.append((list(command), dict(env))) or 0,
    )

    assert runner.atom_lab_smoke() == 0
    assert calls[0][0][1] == "scripts/agent/live_canary.py"
    assert calls[0][1]["ANYTOOLAI_LIVE_CANARY_SURFACE"] == "atom-lab"
    assert calls[0][1]["ANYTOOLAI_ATOM_LAB_ACCESS_CODE"] == "lab-access"
    assert "OPENAI_API_KEY" not in calls[0][1]
    assert "ANYTOOLAI_LIVE_CANARY_TOKEN" not in calls[0][1]
    assert "--atom-lab-run-ids-output" in calls[0][0]
    assert len(calls) == 1
    assert lifecycle == ["quiesce", "resume"]
    assert verified == [expected_run_ids]


def test_atom_lab_history_verifies_complete_terminal_state_for_exact_canary_runs(
    monkeypatch,
) -> None:
    runner = load_runner_module()
    inputs = runner.AtomLabDeploymentInputs(
        dict(ATOM_LAB_DEPLOYMENT_VALUES), 18468, 15468, "https://atom-lab.internal.example"
    )
    requested = []

    def request(url, *, access_code=None):
        run_id = url.rsplit("/", 1)[-1]
        requested.append(run_id)
        if run_id == "run-missing":
            return 404, b'{"error": {"code": "not_found"}}', "application/json"
        payload = {
            "run_id": run_id,
            "status": "succeeded",
            "snapshot": {"atom_id": "A01"},
            "runtime_ids": {
                "scenario_session_id": "session-1",
                "job_id": "job-1",
                "action_run_id": "action-1",
                "artifact_id": "artifact-1",
            },
            "result": {},
            "finished_at": "2026-09-28T12:00:00Z",
        }
        if run_id == "run-queued":
            payload.update(status="queued", result=None, finished_at=None)
        elif run_id == "run-no-snapshot":
            payload["snapshot"] = None
        elif run_id == "run-no-runtime":
            payload["runtime_ids"]["action_run_id"] = None
        elif run_id == "run-no-result":
            payload["result"] = None
        elif run_id == "run-no-finished-at":
            payload["finished_at"] = None
        return 200, json.dumps(payload).encode(), "application/json"

    monkeypatch.setattr(runner, "_atom_lab_request", request)

    invalid = runner._atom_lab_invalid_terminal_history_run_ids(
        inputs,
        (
            "run-valid",
            "run-missing",
            "run-queued",
            "run-no-snapshot",
            "run-no-runtime",
            "run-no-result",
            "run-no-finished-at",
        ),
    )

    assert invalid == (
        "run-missing",
        "run-queued",
        "run-no-snapshot",
        "run-no-runtime",
        "run-no-result",
        "run-no-finished-at",
    )
    assert requested[0] == "run-valid"


def test_atom_lab_canary_run_ids_reject_stale_or_incomplete_manifest(tmp_path) -> None:
    runner = load_runner_module()
    manifest = tmp_path / "run-ids.json"
    manifest.write_text(json.dumps({"run_ids": ["old-run"]}), encoding="utf-8")

    with pytest.raises(ValueError, match="missing or invalid"):
        runner._atom_lab_canary_run_ids(manifest)


@pytest.mark.parametrize("project", ["prod", "atom_lab"])
def test_deployment_lock_path_is_shared_across_checkouts(monkeypatch, tmp_path, project):
    runner = load_runner_module()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    path = getattr(runner, f"_{project}_deployment_lock_path")
    first = path()
    checkout = tmp_path / "other-checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    monkeypatch.setattr(runner, "ROOT", checkout)
    monkeypatch.setenv("TMPDIR", str(checkout))
    assert path() == first
    assert (
        runner._prod_deployment_lock_path().parent == runner._atom_lab_deployment_lock_path().parent
    )
    with runner._DeploymentLock(first, "test"):
        assert first.is_file()
        if os.name != "nt":
            assert stat.S_IMODE(first.parent.stat().st_mode) == stat.S_IRWXU
            assert stat.S_IMODE(first.stat().st_mode) == (stat.S_IRUSR | stat.S_IWUSR)


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership, modes and symlink semantics")
@pytest.mark.parametrize(
    "substitution",
    [
        "directory_mode",
        "directory_link",
        "directory_owner",
        "file_link",
        "file_owner",
        "file_mode",
        "hardlink",
        "fifo",
        "ancestor_mode",
    ],
)
def test_deployment_lock_rejects_unsafe_storage(monkeypatch, tmp_path, substitution):
    runner = load_runner_module()
    directory = tmp_path / "locks"
    directory.mkdir(mode=0o700)
    path = directory / "deploy.lock"
    target = tmp_path / "untouched"
    target.write_bytes(b"unchanged")
    if substitution == "directory_mode":
        directory.chmod(0o755)
    elif substitution == "directory_link":
        directory.rmdir()
        directory.symlink_to(tmp_path, target_is_directory=True)
    elif substitution == "directory_owner":
        monkeypatch.setattr(runner.os, "geteuid", lambda: directory.stat().st_uid + 1)
    elif substitution == "file_link":
        path.symlink_to(target)
    elif substitution == "hardlink":
        path.hardlink_to(target)
    elif substitution == "fifo":
        os.mkfifo(path, mode=0o600)
    elif substitution == "ancestor_mode":
        tmp_path.chmod(0o777)
    else:
        path.write_bytes(b"marker")
        path.chmod(0o600)
        if substitution == "file_mode":
            path.chmod(0o644)
        else:
            real_fstat = runner.os.fstat

            def foreign_owner(fd):
                info = list(real_fstat(fd))
                info[4] += 1
                return os.stat_result(info)

            monkeypatch.setattr(runner.os, "fstat", foreign_owner)
    with (
        pytest.raises(runner.DeploymentLockError, match="unsafe lock"),
        runner._DeploymentLock(path, "test"),
    ):
        pytest.fail("unsafe storage accepted")
    assert target.read_bytes() == b"unchanged"


@pytest.mark.parametrize("project", ["prod", "atom_lab"])
@pytest.mark.parametrize("crash", [False, True])
def test_deployment_lock_cross_checkout_process_release(monkeypatch, tmp_path, project, crash):
    runner = load_runner_module()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    # Load a separate copy of the runner from a different checkout and working directory.
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    script = checkout / "scripts" / "agent" / "runner.py"
    script.parent.mkdir(parents=True)
    shutil.copyfile(Path(runner.__file__), script)
    shutil.copyfile(
        Path(runner.__file__).with_name("deployment_lock_acl.ps1"),
        script.with_name("deployment_lock_acl.ps1"),
    )
    code = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location('runner', sys.argv[1])
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
from pathlib import Path
runner._deployment_user_home = lambda: Path(sys.argv[3])
with getattr(runner, '_' + sys.argv[2] + '_deployment_lock')():
    print('locked', flush=True)
    sys.stdin.readline()
"""
    child_env = dict(os.environ)
    for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "TMPDIR"):
        child_env[key] = str(checkout / "different-environment")
    with subprocess.Popen(
        [sys.executable, "-c", code, str(script), project, str(tmp_path)],
        env=child_env,
        cwd=checkout,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            # Bound readiness waits so a broken child cannot hang the test suite.
            with concurrent.futures.ThreadPoolExecutor() as pool:
                ready = pool.submit(child.stdout.readline)
                try:
                    assert ready.result(timeout=15).strip() == "locked"
                except BaseException:
                    child.kill()
                    raise
            lock = getattr(runner, f"_{project}_deployment_lock")
            with pytest.raises(runner.DeploymentLockError, match="already running"), lock():
                pytest.fail("competing checkout acquired lock")
            if crash:
                child.kill()
            else:
                child.stdin.write("exit\n")
                child.stdin.flush()
            child.wait(timeout=15)
            if not crash:
                assert child.returncode == 0, child.stderr.read()
            with lock():
                pass
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=15)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory permission enforcement")
@pytest.mark.parametrize("project", ["prod", "atom_lab"])
def test_deployment_lock_unsafe_directory_stops_before_compose(
    monkeypatch, tmp_path, capsys, project
):
    runner = load_runner_module()
    path = getattr(runner, f"_{project}_deployment_lock_path")()
    path.parent.mkdir(mode=0o700, parents=True)
    path.parent.chmod(0o755)
    if project == "prod":
        monkeypatch.setattr(runner, "_prod_up_locked", lambda: pytest.fail("reached Compose"))
        assert runner.prod_up() == 1
    else:
        monkeypatch.setattr(runner, "_atom_lab_up_locked", lambda: pytest.fail("reached Compose"))
        assert runner.atom_lab_up() == 1
    assert "unsafe lock directory" in capsys.readouterr().err


def test_deployment_lock_open_permission_error_is_not_contention(monkeypatch, tmp_path):
    runner = load_runner_module()

    def denied(*args, **kwargs):
        raise PermissionError(runner.errno.EACCES, "access denied")

    with monkeypatch.context() as patch:
        patch.setattr(runner.os, "open", denied)
        with (
            pytest.raises(runner.DeploymentLockError, match="could not open"),
            runner._DeploymentLock(tmp_path / "deploy.lock", "test"),
        ):
            pytest.fail("permission denied file opened")


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory ownership regression")
@pytest.mark.parametrize("mode", [0o755, 0o1777, 0o777])
@pytest.mark.parametrize("location", ["inside", "above"])
def test_deployment_lock_unsafe_ancestor_replacement_with_live_holder(
    monkeypatch, tmp_path, mode, location
):
    runner = load_runner_module()
    home = tmp_path
    if location == "above":
        (tmp_path / "unsafe-parent").mkdir(mode=0o700)
        home = tmp_path / "unsafe-parent" / "deploy-home"
        home.mkdir(mode=0o700)
        monkeypatch.setattr(runner, "_deployment_user_home", lambda: home)
    path = runner._prod_deployment_lock_path()
    runner._prepare_deployment_lock_directory(path)
    code = """
import runpy, sys
from pathlib import Path
runner = runpy.run_path(sys.argv[1])
runner['_DeploymentLock'].__enter__.__globals__['_deployment_user_home'] = lambda: Path(sys.argv[3])
with runner['_DeploymentLock'](Path(sys.argv[2]), 'holder'):
    print('locked', flush=True)
    sys.stdin.readline()
"""
    with subprocess.Popen(
        [sys.executable, "-c", code, runner.__file__, str(path), str(home)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            with concurrent.futures.ThreadPoolExecutor() as pool:
                ready = pool.submit(child.stdout.readline)
                try:
                    assert ready.result(timeout=15).strip() == "locked"
                except BaseException:
                    child.kill()
                    raise
            ancestor = path.parent.parent if location == "inside" else home.parent
            ancestor.chmod(mode)
            # Model the attacker's UID without requiring chown/root in the test environment.
            real_lstat = Path.lstat

            def foreign_ancestor(directory, *args, **kwargs):
                info = real_lstat(directory, *args, **kwargs)
                if directory == ancestor and not (location == "above" and mode & stat.S_IWOTH):
                    fields = list(info)
                    fields[4] = os.geteuid() + 1
                    return os.stat_result(fields)
                return info

            monkeypatch.setattr(Path, "lstat", foreign_ancestor)
            replaced = path.parent if location == "inside" else home
            replaced.rename(ancestor / "held-locks")
            with (
                pytest.raises(runner.DeploymentLockError, match="untrusted owner"),
                runner._prod_deployment_lock(),
            ):
                pytest.fail("second deployment acquired a replacement lock inode")
            assert not path.exists()
            assert child.poll() is None
        finally:
            child.kill()
            child.wait(timeout=15)


@pytest.mark.skipif(os.name != "nt", reason="Windows DACL enforcement")
@pytest.mark.parametrize("target_kind", ["ancestor", "directory", "file"])
def test_deployment_lock_rejects_permissive_windows_acl(tmp_path, target_kind):
    runner = load_runner_module()
    path = runner._prod_deployment_lock_path()
    with runner._prod_deployment_lock():
        pass
    target = {"ancestor": path.parent.parent, "directory": path.parent, "file": path}[target_kind]
    subprocess.run(
        ["icacls.exe", str(target), "/grant", "*S-1-1-0:M"],
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        with (
            pytest.raises(runner.DeploymentLockError, match="unsafe lock permissions"),
            runner._prod_deployment_lock(),
        ):
            pytest.fail("Everyone may mutate the lock path")
    finally:
        subprocess.run(
            ["icacls.exe", str(target), "/remove:g", "*S-1-1-0"],
            check=True,
            capture_output=True,
            text=True,
        )


@pytest.mark.skipif(os.name != "nt", reason="Windows intermediate junction regression")
def test_deployment_lock_rejects_windows_ancestor_junction(tmp_path):
    runner = load_runner_module()
    path = runner._prod_deployment_lock_path()
    path.parent.parent.parent.mkdir(parents=True)
    target = tmp_path / "shared-storage"
    target.mkdir()
    junction = path.parent.parent
    subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(junction), str(target)],
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        with (
            pytest.raises(runner.DeploymentLockError, match="links are not allowed"),
            runner._prod_deployment_lock(),
        ):
            pytest.fail("intermediate junction accepted")
        assert not (target / "deployment-locks").exists()
    finally:
        junction.rmdir()


@pytest.mark.parametrize("outcome", ["ok", "failure", "empty", "missing", "timeout"])
def test_windows_lock_acl_inspection_fails_closed(monkeypatch, tmp_path, outcome):
    runner = load_runner_module()

    def inspect(command, **kwargs):
        assert command == [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "RemoteSigned",
            "-File",
            str(Path(runner.__file__).with_name("deployment_lock_acl.ps1")),
        ]
        assert json.loads(kwargs["input"]) == [str(tmp_path)]
        if outcome == "missing":
            raise FileNotFoundError("PowerShell unavailable")
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return subprocess.CompletedProcess(
            command,
            1 if outcome == "failure" else 0,
            "deployment-lock-acl-ok\n" if outcome == "ok" else "",
            "ACL error",
        )

    monkeypatch.setattr(runner.subprocess, "run", inspect)
    if outcome == "ok":
        runner._validate_windows_lock_permissions([tmp_path])
    else:
        with pytest.raises(OSError, match="unsafe lock permissions"):
            runner._validate_windows_lock_permissions([tmp_path])


@pytest.mark.skipif(os.name == "nt", reason="POSIX account database")
def test_deployment_identity_uses_account_home_not_environment(monkeypatch, tmp_path):
    runner = load_runner_module(isolate_profile=False)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path)))
    first = runner._prod_deployment_lock_path()
    for key in ("HOME", "USERPROFILE", "LOCALAPPDATA"):
        monkeypatch.setenv(key, str(tmp_path / "different-profile"))
    assert runner._prod_deployment_lock_path() == first
    assert first.is_relative_to(tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="Windows system profile API")
def test_windows_deployment_identity_ignores_profile_environment(monkeypatch, tmp_path):
    runner = load_runner_module(isolate_profile=False)
    first = runner._prod_deployment_lock_path()
    for key in ("HOME", "USERPROFILE", "LOCALAPPDATA"):
        monkeypatch.setenv(key, str(tmp_path / "different-profile"))
    assert runner._prod_deployment_lock_path() == first


@pytest.mark.skipif(os.name != "nt", reason="Windows inherit-only ACL and PS7 module environment")
@pytest.mark.parametrize("sid", ["S-1-3-0", "S-1-3-4", "S-1-1-0"])
def test_windows_lock_inherit_only_owner_and_module_environment(monkeypatch, tmp_path, sid):
    runner = load_runner_module()
    path = runner._prod_deployment_lock_path()
    runner._prepare_deployment_lock_directory(path)
    inheritance = "(OI)(CI)" if sid == "S-1-3-4" else "(OI)(CI)(IO)"
    subprocess.run(
        ["icacls.exe", str(path.parent), "/grant", f"*{sid}:{inheritance}F"],
        check=True,
        capture_output=True,
        text=True,
    )
    # Force the known PS7 -> Python -> Windows PowerShell failure mode.
    inherited_modules = os.environ.get("PSMODULEPATH", "")
    pwsh = shutil.which("pwsh.exe")
    if pwsh is not None:
        inherited_modules = str(Path(pwsh).parent / "Modules") + ";" + inherited_modules
    monkeypatch.setenv("PSMODULEPATH", inherited_modules)
    try:
        if sid in {"S-1-3-0", "S-1-3-4"}:
            with runner._prod_deployment_lock():
                pass
        else:
            with (
                pytest.raises(runner.DeploymentLockError, match="unsafe lock permissions"),
                runner._prod_deployment_lock(),
            ):
                pytest.fail("untrusted inherit-only write grant accepted")
    finally:
        subprocess.run(
            ["icacls.exe", str(path.parent), "/remove:g", f"*{sid}"],
            check=True,
            capture_output=True,
            text=True,
        )


@pytest.mark.skipif(os.name == "nt", reason="POSIX account-home alias swap with live flock holder")
@pytest.mark.parametrize("parent_mode", [0o700, 0o777])
def test_deployment_lock_rejects_account_home_alias_swap(monkeypatch, tmp_path, parent_mode):
    runner = load_runner_module(isolate_profile=False)
    homes = [tmp_path / "deploy-home-A", tmp_path / "deploy-home-B"]
    paths = []
    for home in homes:
        home.mkdir(mode=0o700)
        monkeypatch.setattr(
            pwd, "getpwuid", lambda uid, home=home: SimpleNamespace(pw_dir=str(home))
        )
        path = runner._prod_deployment_lock_path()
        runner._prepare_deployment_lock_directory(path)
        paths.append(path)
    namespace = tmp_path / "alias-parent"
    namespace.mkdir(mode=parent_mode)
    alias = namespace / "account-home"
    alias.symlink_to(homes[0], target_is_directory=True)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(alias)))
    assert runner._deployment_user_home() == alias
    # Model the first process's lock under the formerly resolved target, while the alias changes.
    code = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
print('locked', flush=True)
sys.stdin.readline()
os.close(fd)
"""
    with subprocess.Popen(
        [sys.executable, "-c", code, str(paths[0])],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            with concurrent.futures.ThreadPoolExecutor() as pool:
                ready = pool.submit(child.stdout.readline)
                try:
                    assert ready.result(timeout=15).strip() == "locked"
                except BaseException:
                    child.kill()
                    raise
            for target in homes:
                alias.unlink()
                alias.symlink_to(target, target_is_directory=True)
                with (
                    pytest.raises(runner.DeploymentLockError, match="unsafe lock directory"),
                    runner._prod_deployment_lock(),
                ):
                    pytest.fail("account-home alias selected an independent lock inode")
                assert child.poll() is None
            assert not paths[1].exists()
        finally:
            child.kill()
            child.wait(timeout=15)


@pytest.mark.skipif(os.name != "nt", reason="Windows account-profile junction")
def test_windows_account_profile_junction_is_not_resolved(monkeypatch, tmp_path):
    runner = load_runner_module(isolate_profile=False)
    target = tmp_path / "real-profile"
    target.mkdir()
    alias = tmp_path / "profile-alias"
    subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(alias), str(target)],
        check=True,
        capture_output=True,
        text=True,
    )

    class ProfileQuery:
        def __call__(self, hwnd, folder, token, flags, buffer):
            buffer.value = str(alias)
            return 0

    monkeypatch.setattr(
        runner.ctypes,
        "WinDLL",
        lambda *args, **kwargs: SimpleNamespace(SHGetFolderPathW=ProfileQuery()),
    )
    try:
        assert runner._deployment_user_home() == alias
        with (
            pytest.raises(runner.DeploymentLockError, match="links are not allowed"),
            runner._prod_deployment_lock(),
        ):
            pytest.fail("account-profile junction selected a resolved namespace")
        assert not (target / "AppData").exists()
    finally:
        alias.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows read-only descriptors and inherited DACLs")
@pytest.mark.parametrize("access", ["private", "existing_read", "inherited_read"])
def test_windows_deployment_lock_rejects_untrusted_file_read_access(tmp_path, access):
    runner = load_runner_module()
    path = runner._prod_deployment_lock_path()
    runner._prepare_deployment_lock_directory(path)
    if access == "private":
        with runner._prod_deployment_lock():
            assert path.is_file()
        with runner._prod_deployment_lock():
            pass
        return

    if access == "existing_read":
        with runner._prod_deployment_lock():
            pass
        target, grant = path, "*S-1-1-0:R"
    else:
        target, grant = path.parent, "*S-1-1-0:(OI)(CI)(IO)R"
    subprocess.run(
        ["icacls.exe", str(target), "/grant", grant],
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        # Directory read/list grants are allowed; only the lock file's data must be private.
        runner._prepare_deployment_lock_directory(path)
        if access == "existing_read":
            # Reproduce the CRT contract with an actual read-only descriptor and byte lock.
            with path.open("rb") as reader:
                msvcrt.locking(reader.fileno(), msvcrt.LK_NBLCK, 1)
                try:
                    with (
                        pytest.raises(runner.DeploymentLockError, match="unsafe lock permissions"),
                        runner._prod_deployment_lock(),
                    ):
                        pytest.fail("public read-only lock file reached process locking")
                finally:
                    reader.seek(0)
                    msvcrt.locking(reader.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            assert not path.exists()
            with (
                pytest.raises(runner.DeploymentLockError, match="unsafe lock permissions"),
                runner._prod_deployment_lock(),
            ):
                pytest.fail("new lock file inherited untrusted read access")
            assert path.is_file()
            path.unlink()  # Windows deletion also verifies the rejected file handle was closed.
    finally:
        subprocess.run(
            ["icacls.exe", str(target), "/remove:g", "*S-1-1-0"],
            check=True,
            capture_output=True,
            text=True,
        )


@pytest.mark.parametrize("existing", [False, True])
def test_deployment_lock_checks_windows_file_acl_after_open_and_closes_on_failure(
    monkeypatch, tmp_path, existing
):
    runner = load_runner_module()
    path = tmp_path / "deploy.lock"
    if existing:
        path.write_bytes(b"marker")
    # Exercise Windows control flow without replacing the host OS used by pathlib/pytest.
    windows_os = SimpleNamespace(
        **(vars(os) | {"name": "nt", "O_BINARY": getattr(os, "O_BINARY", 0)})
    )
    descriptors = []
    checks = []

    def open_file(*args):
        fd = os.open(*args)
        descriptors.append(fd)
        return fd

    def reject_acl(paths):
        checks.extend(paths)
        assert descriptors and path.is_file()
        assert stat.S_ISREG(os.fstat(descriptors[0]).st_mode)
        raise OSError("unsafe lock permissions: untrusted read grant")

    windows_os.open = open_file
    monkeypatch.setattr(runner, "os", windows_os)
    monkeypatch.setattr(runner, "_prepare_deployment_lock_directory", lambda path: None)
    monkeypatch.setattr(runner, "_validate_windows_lock_permissions", reject_acl)
    with pytest.raises(OSError, match="untrusted read grant"):
        runner._open_deployment_lock(path)
    assert checks == [path]
    with pytest.raises(OSError) as closed:
        os.fstat(descriptors[0])
    assert closed.value.errno == runner.errno.EBADF


def test_automated_python_installs_check_locks_and_use_shared_build_config():
    runner = load_runner_module()
    for relative in (
        ".github/workflows/backend.yml",
        ".github/actions/compose-stack-check/action.yml",
        "infra/docker/platform-api.Dockerfile",
        "infra/docker/platform-worker.Dockerfile",
    ):
        for line in (runner.ROOT / relative).read_text().splitlines():
            if "uv sync " in line:
                assert "--locked" in line, (relative, line)
                assert "--config-file" in line, (relative, line)
                assert "infra/python/uv-build.toml" in line, (relative, line)
            if "uv run " in line:
                assert "uv run --no-sync " in line, (relative, line)
            if "uv pip install " in line:
                assert "--config-file infra/python/uv-build.toml" in line, (relative, line)


def test_profile_check_args_accepts_selected_ab_policy_and_rejects_default():
    runner = load_runner_module()
    manifest = {
        "container_products_root": "/app/products",
        "profile_fingerprint": "test",
        "enabled_products": {"acceptance_builder": {
            "provider_policy_ref": "sol_text_generation_v1", "quota_policy_ref": None,
        }},
    }
    assert "acceptance_builder=sol_text_generation_v1,-" in runner._profile_check_args(manifest)
    manifest["enabled_products"]["acceptance_builder"].update(
        provider_policy_ref="default_text_generation_v1"
    )
    with pytest.raises(ValueError, match="non-live provider policy"):
        runner._profile_check_args(manifest)


@pytest.mark.parametrize(
    ("command", "port", "code"),
    [("proposal_ai", 3100, "PAS"), ("client_update_writer", 3200, "CUS"),
     ("brief_decoder", 3300, "BDS"), ("acceptance_builder", 3400, "ABS"),
     ("task_finder", 3500, "TFS"), ("send_ready", 3600, "SRS")],
)
def test_product_smoke_preserves_command_configuration(monkeypatch, command, port, code):
    runner = load_runner_module()
    calls = []
    monkeypatch.setattr(runner, "runtime_identity", lambda: SimpleNamespace(api_url="http://api", database_url="postgresql://test"))
    monkeypatch.setattr(runner, "_check_ports_available", lambda *args: True)
    monkeypatch.setattr(runner, "run_with_env", lambda *args: 0)
    monkeypatch.setattr(runner, "_serve_web_mirror_and_run_smoke", lambda **kwargs: calls.append(kwargs) or 0)
    assert getattr(runner, f"{command}_smoke")() == 0
    assert calls[0]["web_mirror_port"] == port
    assert calls[0]["readiness_error_code"] == f"{code}002"
    assert calls[0]["smoke_pnpm_filter"] == f"@anytoolai/{command.replace('_', '-')}-smoke"
    assert calls[0]["env"]["PLATFORM_API_BASE_URL"] == "http://api"
    assert calls[0]["smoke_extra_env"]["DATABASE_URL"] == "postgresql://test"


@pytest.mark.parametrize("failure", ["port", "build"])
def test_product_smoke_does_not_launch_after_preflight_failure(monkeypatch, failure):
    runner = load_runner_module()
    monkeypatch.setattr(runner, "runtime_identity", lambda: SimpleNamespace(api_url="http://api"))
    monkeypatch.setattr(runner, "_check_ports_available", lambda *args: failure != "port")
    monkeypatch.setattr(runner, "run_with_env", lambda *args: 7)
    monkeypatch.setattr(runner, "_serve_web_mirror_and_run_smoke", lambda **kwargs: pytest.fail("must not serve"))
    assert runner.proposal_ai_smoke() == (1 if failure == "port" else 7)


def _production_manifest():
    return {
        "generated_products_root": "C:/generated/products",
        "container_products_root": "/app/products",
        "profile_fingerprint": "fingerprint",
        "unmetered_product_ids": [],
        "source_products_root": "C:/source/products",
        "source_fingerprint": "source-fingerprint",
        "enabled_products": {
            "proposal_ai": {
                "provider_policy_ref": "default_text_generation_v1",
                "quota_policy_ref": "proposal_ai.guest_quota_v1",
            }
        },
    }


def _record_readiness_checks(monkeypatch, runner):
    urls: list[str] = []
    commands: list[list[str]] = []
    monkeypatch.setattr(runner, "_wait_for_http_ok", lambda url, timeout: urls.append(url) or True)
    monkeypatch.setattr(runner, "_check_source_fingerprint", lambda manifest, env: 0)
    monkeypatch.setattr(
        runner, "run_with_env", lambda command, env: commands.append(list(command)) or 0
    )
    return urls, commands


def _atom_lab_http_response(url, *, access_code=None, denial_body):
    if url.endswith("/atom-lab"):
        return 200, b"html", "text/html"
    if url.endswith(".css"):
        return 200, b"css", "text/css"
    if url.endswith(".mjs"):
        return 200, b"js", "application/javascript"
    if access_code == "lab-access":
        catalog = [{"atom_id": f"A{index:02d}"} for index in range(1, 12)]
        return 200, json.dumps(catalog).encode(), "application/json"
    return 401, denial_body, "application/json"
