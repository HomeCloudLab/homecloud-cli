"""CLI credential precedence, ``--profile`` semantics and ``configure --set-default``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from homecloud_cli.cli import app
from homecloud_core.config import ProfileConfig, current_default_profile, load_credentials, upsert_profile
from homecloud_core.env import set_cli_credentials

_VARS = (
    "HOMECLOUD_PROFILE",
    "HC_PROFILE",
    "HOMECLOUD_ACCESS_KEY_ID",
    "HC_ACCESS_KEY_ID",
    "HOMECLOUD_SECRET_ACCESS_KEY",
    "HC_SECRET_ACCESS_KEY",
    "HOMECLOUD_APEX",
    "HC_APEX",
)


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # setenv("") registers a restore so values written by main_callback never leak.
    for name in _VARS:
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))
    set_cli_credentials(None, None)
    yield
    set_cli_credentials(None, None)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _profiles() -> None:
    upsert_profile(
        ProfileConfig(name="alpha", access_key_id="AK_ALPHA", secret_access_key="S_ALPHA"),
        make_default=True,
    )
    upsert_profile(
        ProfileConfig(name="beta", access_key_id="AK_BETA", secret_access_key="S_BETA"),
        make_default=False,
    )


def _show(runner: CliRunner, *args: str) -> tuple[int, dict | str]:
    result = runner.invoke(app, [*args, "config", "show", "--output", "json"])
    if result.exit_code != 0:
        return result.exit_code, result.output + (result.stderr if result.stderr_bytes else "")
    return 0, json.loads(result.stdout)


def test_profile_flag_beats_env_keys(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    _profiles()
    monkeypatch.setenv("HOMECLOUD_ACCESS_KEY_ID", "AK_ENV")
    monkeypatch.setenv("HOMECLOUD_SECRET_ACCESS_KEY", "S_ENV")
    code, data = _show(runner, "--profile", "beta")
    assert code == 0
    assert data["profile"] == "beta"
    assert data["access_key_id"] == "AK_BETA"
    assert data["credential_source"] == "profile:beta"
    assert data["env_keys_present"] is True
    assert data["env_keys_ignored"] is True


def test_env_keys_used_without_profile_flag(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    _profiles()
    monkeypatch.setenv("HOMECLOUD_ACCESS_KEY_ID", "AK_ENV")
    monkeypatch.setenv("HOMECLOUD_SECRET_ACCESS_KEY", "S_ENV")
    code, data = _show(runner)
    assert code == 0
    assert data["access_key_id"] == "AK_ENV"
    assert data["credential_source"] == "env"
    assert data["env_keys_ignored"] is False


def test_explicit_flags_beat_profile_and_env(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    _profiles()
    monkeypatch.setenv("HOMECLOUD_ACCESS_KEY_ID", "AK_ENV")
    monkeypatch.setenv("HOMECLOUD_SECRET_ACCESS_KEY", "S_ENV")
    code, data = _show(
        runner, "--profile", "beta", "--access-key-id", "AK_FLAG", "--secret-access-key", "S_FLAG"
    )
    assert code == 0
    assert data["access_key_id"] == "AK_FLAG"
    assert data["credential_source"] == "cli-flag"


def test_flags_do_not_leak_between_invocations(runner: CliRunner) -> None:
    _profiles()
    _show(runner, "--access-key-id", "AK_FLAG", "--secret-access-key", "S_FLAG")
    code, data = _show(runner)
    assert code == 0
    assert data["credential_source"] == "profile:alpha"


def test_missing_profile_errors_with_hint(runner: CliRunner) -> None:
    _profiles()
    result = runner.invoke(app, ["--profile", "hc_default", "config", "show"])
    assert result.exit_code == 1
    combined = result.output
    assert "Profile not found: hc_default" in combined
    assert "homecloud configure --profile hc_default" in combined


def test_profile_without_keys_does_not_borrow_env_keys(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: `so sync --profile hc_default` after removing that profile's keys."""
    _profiles()
    upsert_profile(ProfileConfig(name="hc_default"), make_default=False)
    monkeypatch.setenv("HOMECLOUD_ACCESS_KEY_ID", "AK_ENV")
    monkeypatch.setenv("HOMECLOUD_SECRET_ACCESS_KEY", "S_ENV")
    code, data = _show(runner, "--profile", "hc_default")
    assert code == 0
    assert data["has_access_key"] is False
    assert data["credential_source"] == "none"
    assert data["env_keys_ignored"] is True


# --- configure ----------------------------------------------------------------


def test_configure_first_profile_becomes_default(runner: CliRunner) -> None:
    result = runner.invoke(app, ["configure", "--profile", "one"], input="AK1\nS1\n")
    assert result.exit_code == 0, result.output
    assert current_default_profile() == "one"
    assert "Default profile: one" in result.output


def test_configure_does_not_steal_default(runner: CliRunner) -> None:
    _profiles()
    result = runner.invoke(app, ["configure", "--profile", "gamma"], input="AK_G\nS_G\n")
    assert result.exit_code == 0, result.output
    creds = load_credentials()
    assert creds.profiles["gamma"].access_key_id == "AK_G"
    assert creds.default_profile == "alpha"
    assert "Default profile: alpha (unchanged)" in result.output
    assert "--set-default" in result.output


def test_configure_set_default_flag(runner: CliRunner) -> None:
    _profiles()
    result = runner.invoke(
        app, ["configure", "--profile", "gamma", "--set-default"], input="AK_G\nS_G\n"
    )
    assert result.exit_code == 0, result.output
    assert load_credentials().default_profile == "gamma"
    assert "Default profile: gamma" in result.output


def test_configure_import_respects_default(runner: CliRunner, tmp_path: Path) -> None:
    _profiles()
    f = tmp_path / "creds.json"
    f.write_text(json.dumps({"access_key_id": "AK_I", "secret_access_key": "S_I"}), encoding="utf-8")
    result = runner.invoke(app, ["configure", "import", str(f), "--profile", "imp"])
    assert result.exit_code == 0, result.output
    assert load_credentials().default_profile == "alpha"
    result = runner.invoke(app, ["configure", "import", str(f), "--profile", "imp2", "--set-default"])
    assert result.exit_code == 0, result.output
    assert load_credentials().default_profile == "imp2"
