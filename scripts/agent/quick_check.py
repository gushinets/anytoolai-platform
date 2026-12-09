#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VENV_DIR = ROOT / ".quick-check-venv"
LEGACY_VENV_DIR = ROOT / ".venv" / "quick-check"
TMP_ROOT = ROOT / ".quick-check-tmp"
PYTEST_BASETEMP_ROOT = TMP_ROOT / "pytest-runs"
MINIMUM_PYTHON = (3, 12)
EDITABLE_PROJECTS = [
    ROOT / "packages" / "backend" / "platform-sdk",
    ROOT / "packages" / "backend" / "platform-core",
    ROOT / "packages" / "backend" / "platform-actions",
    # apps/platform-api's composition root (bootstrap.py) imports FreelancerSuiteBundle as its
    # production default (ANY-32) -- this must install before apps/platform-api's own editable
    # install below, or importing anytoolai_platform_api.bootstrap during apps/platform-api/tests
    # (part of PYTEST_TARGETS) fails with ModuleNotFoundError.
    ROOT / "packages" / "backend" / "product-platforms" / "freelancer-suite",
    ROOT / "apps" / "platform-api",
    ROOT / "apps" / "platform-worker",
]
PYTEST_TARGETS = [
    "tests/architecture",
    "tests/test_quick_check.py",
    "tests/test_runner.py",
    "tests/test_image_deploy.py",
    "tests/test_manifest_conformance.py",
    "tests/test_validate_configs.py",
    "tests/test_contextual_review_deployment.py",
    "tests/test_docs_generation.py",
    "tests/test_validate_docs.py",
    "tests/test_validate_pr_metadata.py",
    "tests/test_validate_architecture_imports.py",
    "tests/test_ci_validator_scaling.py",
    "tests/test_collect_context.py",
    "tests/test_kernel_demo_smoke.py",
    "tests/test_atoms_proof.py",
    "tests/test_live_canary.py",
    "tests/test_proposal_ai_eval.py",
    "tests/test_client_update_writer_eval.py",
    "tests/test_brief_language_eval.py",
    "packages/backend/platform-sdk/tests",
    "packages/backend/platform-core/tests",
    "packages/backend/platform-actions/tests",
    "apps/platform-api/tests",
    "apps/platform-worker/tests",
]
FAST_PYTEST_MARK_EXPRESSION = "not slow"


def print_command(command: Sequence[str]) -> None:
    print("+ " + " ".join(command), flush=True)


def baseline_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy() if base is None else dict(base)
    env.pop("PYTHONPATH", None)
    return env


def runtime_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = baseline_env(base)
    tmp_dir = TMP_ROOT / "tmp"
    uv_cache_dir = TMP_ROOT / "uv-cache"
    pip_cache_dir = TMP_ROOT / "pip-cache"
    pytest_tmp_dir = TMP_ROOT / "pytest"
    for path in (tmp_dir, uv_cache_dir, pip_cache_dir, pytest_tmp_dir, PYTEST_BASETEMP_ROOT):
        path.mkdir(parents=True, exist_ok=True)
    env["TMPDIR"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    env["TEMP"] = str(tmp_dir)
    env["UV_CACHE_DIR"] = str(uv_cache_dir)
    env["PIP_CACHE_DIR"] = str(pip_cache_dir)
    env["PYTEST_DEBUG_TEMPROOT"] = str(pytest_tmp_dir)
    if sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        env["VIRTUAL_ENV"] = str(environment_root())
    return env


def pytest_basetemp() -> Path:
    return PYTEST_BASETEMP_ROOT / f"run-{os.getpid()}"


def pytest_command() -> list[str]:
    return [
        sys.executable,
        "-m",
        "pytest",
        "-m",
        FAST_PYTEST_MARK_EXPRESSION,
        "--basetemp",
        str(pytest_basetemp()),
        "--durations=25",
        *PYTEST_TARGETS,
    ]


def run(command: Sequence[str]) -> int:
    print_command(command)
    try:
        completed = subprocess.run(
            list(command),
            cwd=ROOT,
            env=runtime_env(),
            shell=False,
            check=False,
        )
    except FileNotFoundError as exc:
        print(f"Command not found: {exc.filename}", file=sys.stderr)
        return 127
    return completed.returncode


def run_with_env(command: Sequence[str], env: dict[str, str]) -> int:
    print_command(command)
    try:
        completed = subprocess.run(
            list(command),
            cwd=ROOT,
            env=runtime_env(env),
            shell=False,
            check=False,
        )
    except FileNotFoundError as exc:
        print(f"Command not found: {exc.filename}", file=sys.stderr)
        return 127
    return completed.returncode


def run_sequence(commands: Sequence[Sequence[str]]) -> int:
    for command in commands:
        exit_code = run(command)
        if exit_code != 0:
            return exit_code
    return 0


def venv_python() -> Path:
    scripts_dir = "Scripts" if os.name == "nt" else "bin"
    python_name = "python.exe" if os.name == "nt" else "python"
    return VENV_DIR / scripts_dir / python_name


def bootstrap_marker() -> Path:
    return venv_python().parent / ".bootstrap-complete"


# ANY-390 code-review finding: .quick-check-venv is gitignored and survives pulls/branch
# switches, so a marker that only records "some previous bootstrap completed" goes stale the
# moment uv.lock or an editable project's own pyproject.toml changes underneath it -- the venv's
# installed packages no longer match what quick-check would install today. Fingerprinting these
# inputs and storing the fingerprint in the marker (runner.py's quick_check_venv_ready() recomputes
# and compares it) turns that drift back into a clear ENV001 instead of a stale-venv PROOF000.
DEPENDENCY_FINGERPRINT_INPUTS = [
    ROOT / "uv.lock",
    ROOT / "pyproject.toml",
    ROOT / "infra" / "python" / "uv-build.toml",
    *(project / "pyproject.toml" for project in EDITABLE_PROJECTS),
]


def dependency_fingerprint() -> str:
    digest = hashlib.sha256()
    for path in DEPENDENCY_FINGERPRINT_INPUTS:
        digest.update(path.read_bytes() if path.exists() else b"")
        digest.update(b"\0")
    return digest.hexdigest()


def uv_executable() -> str:
    candidate = shutil.which("uv")
    return candidate if candidate is not None else "uv"


def uv_install_command(*args: str, python: str) -> list[str]:
    return [
        uv_executable(), "pip", "install", "--config-file",
        str(ROOT / "infra" / "python" / "uv-build.toml"), "--python", python, *args,
    ]


def uv_sync_command(*args: str, python: str) -> list[str]:
    return [
        uv_executable(), "sync", "--config-file",
        str(ROOT / "infra" / "python" / "uv-build.toml"),
        "--python", python, "--active", *args,
    ]


def python_version(python_executable: Path) -> tuple[int, int] | None:
    try:
        completed = subprocess.run(
            [str(python_executable), "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
            cwd=ROOT,
            env=runtime_env(),
            shell=False,
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return None
    if completed.returncode != 0:
        return None
    version_text = completed.stdout.strip()
    try:
        major, minor = version_text.split(".", maxsplit=1)
        return int(major), int(minor)
    except ValueError:
        return None


def recreate_virtualenv() -> None:
    shutil.rmtree(VENV_DIR, ignore_errors=True)


def migrate_legacy_virtualenv() -> None:
    if not LEGACY_VENV_DIR.exists():
        return

    shutil.rmtree(LEGACY_VENV_DIR, ignore_errors=True)

    legacy_parent = LEGACY_VENV_DIR.parent
    try:
        legacy_parent.rmdir()
    except OSError:
        pass


def invoking_python_supported() -> bool:
    return sys.version_info >= MINIMUM_PYTHON


def environment_root() -> Path:
    return Path(sys.prefix).resolve()


def is_quick_check_environment() -> bool:
    try:
        return environment_root() == VENV_DIR.resolve()
    except OSError:
        return False


def is_legacy_quick_check_environment() -> bool:
    try:
        return environment_root() == LEGACY_VENV_DIR.resolve()
    except OSError:
        return False


def _reexec_into(expected_python: Path) -> int:
    """Re-launch this script under expected_python, forwarding CLI args (e.g. --bootstrap-only) --
    without that forwarding, a cold runner would create the venv here, then lose the flag on the
    very re-exec that's supposed to carry it into .quick-check-venv (ANY-390)."""
    env = baseline_env()
    env["ANYTOOLAI_QUICK_CHECK_BOOTSTRAPPED"] = "1"
    return run_with_env([str(expected_python), str(Path(__file__).resolve()), *sys.argv[1:]], env)


def ensure_virtualenv() -> int | None:
    expected_python = venv_python()
    active_legacy_environment = is_legacy_quick_check_environment()
    existing_version = python_version(expected_python) if expected_python.exists() else None
    if is_quick_check_environment():
        migrate_legacy_virtualenv()
        minimum_version = ".".join(str(part) for part in MINIMUM_PYTHON)
        if sys.version_info < MINIMUM_PYTHON:
            print(
                f"Active {VENV_DIR} uses Python {sys.version_info[0]}.{sys.version_info[1]}, "
                f"but quick-check requires >= {minimum_version}. Re-run the command with a "
                "supported interpreter to recreate the environment.",
                file=sys.stderr,
            )
            return 1
        return None

    if existing_version is not None and existing_version < MINIMUM_PYTHON:
        recreate_virtualenv()
        expected_python = venv_python()
        existing_version = None
    elif expected_python.exists() and existing_version is None:
        recreate_virtualenv()
        expected_python = venv_python()

    if not invoking_python_supported():
        minimum_version = ".".join(str(part) for part in MINIMUM_PYTHON)
        if existing_version is not None:
            return _reexec_into(expected_python)
        print(
            f"Quick-check requires Python >= {minimum_version} to create {VENV_DIR}. "
            f"Run it with python{minimum_version} or py -{minimum_version}.",
            file=sys.stderr,
        )
        return 1

    if not expected_python.exists():
        exit_code = run([sys.executable, "-m", "venv", str(VENV_DIR)])
        if exit_code != 0:
            return exit_code

    if is_quick_check_environment():
        migrate_legacy_virtualenv()
        return None
    if os.environ.get("ANYTOOLAI_QUICK_CHECK_BOOTSTRAPPED") == "1":
        print(
            "Quick-check bootstrap expected to re-enter via .quick-check-venv but did not.",
            file=sys.stderr,
        )
        return 1

    if not active_legacy_environment:
        migrate_legacy_virtualenv()

    return _reexec_into(expected_python)


def bootstrap() -> int:
    commands: list[list[str]] = [
        uv_sync_command(
            "--locked",
            "--no-default-groups",
            "--group",
            "dev",
            python=sys.executable,
        ),
    ]
    for project in EDITABLE_PROJECTS:
        commands.append(
            uv_install_command(
                "--no-deps",
                "-e",
                str(project),
                python=sys.executable,
            )
        )
    # ANY-390: clear any marker left by a prior successful bootstrap before this attempt runs --
    # otherwise a re-bootstrap that fails (stale lock, broken install) would leave a stale marker
    # in place and runner.py's readiness check would treat a now-possibly-broken venv as ready.
    bootstrap_marker().unlink(missing_ok=True)
    exit_code = run_sequence(commands)
    if exit_code == 0:
        # atoms-proof/live-canary treat this marker's absence (or a fingerprint mismatch) as "venv
        # incomplete/stale" -- without it, a bootstrap interrupted mid-way (venv created, some
        # editable installs still missing) or a stale post-pull venv would pass runner.py's old
        # exists()-only check and fail deep inside the child script with a raw ModuleNotFoundError
        # instead of a clear ENV001.
        bootstrap_marker().write_text(dependency_fingerprint(), encoding="utf-8")
    return exit_code


def main() -> int:
    exit_code = ensure_virtualenv()
    if exit_code is not None:
        return exit_code

    exit_code = bootstrap()
    if exit_code != 0:
        return exit_code

    # ANY-390: live-canary.yml uses this to provision .quick-check-venv (create the venv, install
    # the local editable packages atoms_proof.py/live_canary.py need) without also gating its
    # weekly, credentialed run on this repo's full DB-free pytest suite -- that suite is unrelated
    # to whether the venv is usable, and a single flaky/failing test in it would otherwise fail the
    # job before it ever makes a real provider call.
    if "--bootstrap-only" in sys.argv[1:]:
        return 0

    return run_sequence(
        [
            [sys.executable, "scripts/agent/validate_configs.py"],
            [sys.executable, "scripts/agent/validate_architecture.py"],
            [sys.executable, "scripts/agent/validate_docs.py"],
            [sys.executable, "scripts/agent/runner.py", "generate-docs", "--check"],
            pytest_command(),
        ]
    )


if __name__ == "__main__":
    raise SystemExit(main())
