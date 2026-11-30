"""Requires Docker Compose CLI; config resolution does not require a Docker daemon.

ANY-950: prod-fake-up must not hand live Portal credentials, the Portal URL, or enabled Portal
integration flags to its credential-free stack, wherever the operator configured them.
"""

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONFIG_TIMEOUT_SECONDS = 30
API_PORT = 18750
WEB_PORT = 13750
SYNTHETIC_PORTAL_ENV = {
    "ANYTOOLAI_PORTAL_SERVICE_TOKEN": "any950-current-inbound-token-0123456789abcdef",
    "ANYTOOLAI_PORTAL_SERVICE_TOKEN_PREVIOUS": "any950-previous-inbound-token-0123456789abcdef",
    "ANYTOOLAI_PORTAL_ACCESS_SERVICE_TOKEN": "any950-outbound-access-token-0123456789abcdef",
    "ANYTOOLAI_PORTAL_BASE_URL": "https://portal.any950.invalid",
    "ANYTOOLAI_PORTAL_USAGE_READ_ENABLED": "true",
    "ANYTOOLAI_PORTAL_ACCESS_INVALIDATION_ENABLED": "true",
    "ANYTOOLAI_PORTAL_EXHAUSTION_DELIVERY_ENABLED": "true",
    "NEXT_PUBLIC_PORTAL_AUTHORIZE_URL": "https://portal.any950.invalid/authorize",
}
OPERATOR_PORTS = {
    "ANYTOOLAI_PROD_API_PORT": str(API_PORT),
    "ANYTOOLAI_PROD_WEB_PORT": str(WEB_PORT),
}
API_SECRET_NAMES = (
    "ANYTOOLAI_PORTAL_SERVICE_TOKEN",
    "ANYTOOLAI_PORTAL_SERVICE_TOKEN_PREVIOUS",
    "ANYTOOLAI_PORTAL_ACCESS_SERVICE_TOKEN",
    "ANYTOOLAI_PORTAL_BASE_URL",
)
WORKER_SECRET_NAMES = ("ANYTOOLAI_PORTAL_ACCESS_SERVICE_TOKEN", "ANYTOOLAI_PORTAL_BASE_URL")


def load_runner(home: Path):
    spec = importlib.util.spec_from_file_location(
        "runner_any950", ROOT / "scripts" / "agent" / "runner.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._deployment_user_home = lambda: home
    return module


@pytest.fixture
def clean_env(monkeypatch):
    # Ignore operator secrets and overrides so the matrix is deterministic.
    for key in list(os.environ):
        if key.startswith(("ANYTOOLAI_", "COMPOSE_", "OPENAI_", "NEXT_PUBLIC_")):
            monkeypatch.delenv(key)


def write_env_file(path: Path, values: dict[str, str]) -> None:
    path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")


def copy_compose_files_with_dotenv(runner, directory: Path) -> None:
    # Compose implicitly loads `.env` from the first file's directory; prove the pinned
    # --env-file wins without writing into the real infra/compose/.env.
    directory.mkdir()
    for attribute in ("COMPOSE_FILE", "COMPOSE_PROD_FILE"):
        source = getattr(runner, attribute)
        text = source.read_text(encoding="utf-8").replace(
            "context: ../..", f"context: {json.dumps(ROOT.as_posix())}"
        )
        target = directory / source.name
        target.write_text(text, encoding="utf-8")
        setattr(runner, attribute, target)
    write_env_file(directory / ".env", SYNTHETIC_PORTAL_ENV)


def render_prod_fake_config(monkeypatch, tmp_path: Path, source: str) -> tuple[dict, str]:
    runner = load_runner(tmp_path)
    missing_env_file = tmp_path / "missing.env"
    if source == "env_file":
        env_file = tmp_path / ".env.prod"
        write_env_file(env_file, SYNTHETIC_PORTAL_ENV | OPERATOR_PORTS)
        monkeypatch.setattr(runner, "PROD_ENV_FILE", env_file)
    elif source == "parent_env":
        for key, value in (SYNTHETIC_PORTAL_ENV | OPERATOR_PORTS).items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(runner, "PROD_ENV_FILE", missing_env_file)
    elif source == "parent_env_empty":
        # Present-but-empty secrets would fail platform-api settings validation at startup.
        for key in API_SECRET_NAMES:
            monkeypatch.setenv(key, "")
        for key, value in OPERATOR_PORTS.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(runner, "PROD_ENV_FILE", missing_env_file)
    elif source == "implicit_compose_dotenv":
        for key, value in OPERATOR_PORTS.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(runner, "PROD_ENV_FILE", missing_env_file)
        copy_compose_files_with_dotenv(runner, tmp_path / "compose")
    else:  # pragma: no cover - parametrization guard
        raise AssertionError(source)

    monkeypatch.setattr(runner, "_prod_fake_stack_running", lambda env: False)
    monkeypatch.setattr(runner, "port_available", lambda port: True)
    monkeypatch.setattr(runner, "_prod_fake_ready", lambda *, env: 0)
    captured: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(
        runner,
        "run_with_env",
        lambda command, env, timeout=None: captured.append((list(command), dict(env))) or 0,
    )

    assert runner.prod_fake_up() == 0
    command, env = captured[0]
    assert command[-4:] == ["up", "-d", "--build", "--remove-orphans"]
    result = subprocess.run(
        [*command[:-4], "config", "--format", "json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=CONFIG_TIMEOUT_SECONDS,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout), result.stdout


def assert_unset(environment: dict, name: str) -> None:
    # Compose renders an unresolved bare key as null and then omits it from the container;
    # any string, including "", would reach the service.
    assert environment.get(name) is None, (name, environment.get(name))


@pytest.mark.usefixtures("clean_env")
@pytest.mark.parametrize(
    "source", ["env_file", "parent_env", "parent_env_empty", "implicit_compose_dotenv"]
)
def test_prod_fake_up_compose_model_has_no_live_portal_access(
    monkeypatch, tmp_path: Path, source: str
) -> None:
    config, rendered = render_prod_fake_config(monkeypatch, tmp_path, source)
    services = config["services"]
    api_env = services["platform-api"]["environment"]
    worker_env = services["platform-worker"]["environment"]

    for name in API_SECRET_NAMES:
        assert_unset(api_env, name)
    for name in WORKER_SECRET_NAMES:
        assert_unset(worker_env, name)
    assert api_env["ANYTOOLAI_PORTAL_USAGE_READ_ENABLED"] == "false"
    assert api_env["ANYTOOLAI_PORTAL_ACCESS_INVALIDATION_ENABLED"] == "false"
    assert worker_env["ANYTOOLAI_PORTAL_EXHAUSTION_DELIVERY_ENABLED"] == "false"
    assert services["web-mirror"]["build"]["args"]["NEXT_PUBLIC_PORTAL_AUTHORIZE_URL"] == ""
    for name in (*API_SECRET_NAMES, "NEXT_PUBLIC_PORTAL_AUTHORIZE_URL"):
        assert SYNTHETIC_PORTAL_ENV[name] not in rendered, name

    assert int(services["platform-api"]["ports"][0]["published"]) == API_PORT
    assert int(services["web-mirror"]["ports"][0]["published"]) == WEB_PORT
    assert api_env["ANYTOOLAI_ENABLED_PRODUCT_IDS"] == "kernel_demo"
    assert worker_env["OPENAI_API_KEY"] == ""
