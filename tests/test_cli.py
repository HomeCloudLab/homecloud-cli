from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
import typer
from typer.testing import CliRunner

from homecloud_cli import __version__
from homecloud_cli.cli import app


def _httpx_response(method: str, url: str, status_code: int, **kwargs: object) -> httpx.Response:
    """httpx>=0.28 requires Response.request to be set for error URL formatting."""
    return httpx.Response(status_code, request=httpx.Request(method, url), **kwargs)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_cli_domains_help(runner: CliRunner) -> None:
    result = runner.invoke(app, ["domains", "--help"])
    assert result.exit_code == 0
    assert "list" in result.stdout
    assert "record-create" in result.stdout
    assert "record-update" in result.stdout
    assert "record-delete" in result.stdout
    assert "attach" in result.stdout
    assert "detach" in result.stdout


def test_cli_domains_create_and_attach(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    calls: list[tuple[str, object]] = []

    class FakeDomains:
        def create(self, hostname: str, *, dns_mode: str = "external") -> dict[str, object]:
            calls.append(("create", {"hostname": hostname, "dns_mode": dns_mode}))
            return {"id": "d1", "fqdn": hostname, "dns_mode": dns_mode}

        def create_record(
            self,
            domain_id: str,
            *,
            record_type: str,
            record: str,
            host: str = "",
            ttl: int = 300,
            priority: int | None = None,
            mode: str | None = None,
        ) -> dict[str, object]:
            calls.append(
                (
                    "create_record",
                    {
                        "domain_id": domain_id,
                        "type": record_type,
                        "record": record,
                        "host": host,
                        "ttl": ttl,
                        "priority": priority,
                    },
                )
            )
            return {"id": "rec1", "type": record_type, "host": host}

        def attach(
            self,
            domain_id: str,
            *,
            target_id: str,
            target_type: str = "application",
            host: str = "",
        ) -> dict[str, object]:
            calls.append(
                (
                    "attach",
                    {
                        "domain_id": domain_id,
                        "target_id": target_id,
                        "target_type": target_type,
                        "host": host,
                    },
                )
            )
            return {"id": "a1", "fqdn": "www.example.com", "host": host}

    class FakeClient:
        domains = FakeDomains()

    monkeypatch.setattr("homecloud_cli.cli._client", lambda *args, **kwargs: FakeClient())

    created = runner.invoke(
        app,
        ["domains", "create", "example.com", "--dns-mode", "homecloud", "--output", "json"],
    )
    assert created.exit_code == 0, created.stdout
    assert '"dns_mode": "homecloud"' in created.stdout

    record = runner.invoke(
        app,
        [
            "domains",
            "record-create",
            "d1",
            "--type",
            "A",
            "--record",
            "1.2.3.4",
            "--host",
            "www",
            "--output",
            "json",
        ],
    )
    assert record.exit_code == 0, record.stdout

    attached = runner.invoke(
        app,
        [
            "domains",
            "attach",
            "d1",
            "--target-id",
            "fn-1",
            "--target-type",
            "function",
            "--host",
            "www",
            "--output",
            "json",
        ],
    )
    assert attached.exit_code == 0, attached.stdout
    assert calls == [
        ("create", {"hostname": "example.com", "dns_mode": "homecloud"}),
        (
            "create_record",
            {
                "domain_id": "d1",
                "type": "A",
                "record": "1.2.3.4",
                "host": "www",
                "ttl": 300,
                "priority": None,
            },
        ),
        (
            "attach",
            {
                "domain_id": "d1",
                "target_id": "fn-1",
                "target_type": "function",
                "host": "www",
            },
        ),
    ]


def test_cli_no_args_exits_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Running with no args shows help and must not raise / traceback (PyInstaller)."""
    from homecloud_cli.cli import main

    monkeypatch.setattr(sys, "argv", ["homecloud"])
    # Source install: never auto-install; show help.
    monkeypatch.setenv("HOMECLOUD_NO_AUTO_INSTALL", "1")
    with pytest.raises(SystemExit) as ei:
        main()
    assert ei.value.code == 0


def test_main_propagates_nonzero_exit_from_handled_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``_handle_error`` raises typer.Exit(1); with standalone_mode=False Click
    returns the code, so ``main()`` must turn it into a real process exit status."""
    from homecloud_cli import cli
    from homecloud_core.errors import HomeCloudError

    class _BoomClient:
        @property
        def so(self):
            raise HomeCloudError("Bucket not found")

    monkeypatch.setattr(cli, "_client", lambda *a, **k: _BoomClient())
    monkeypatch.setattr(sys, "argv", ["homecloud", "so", "ls", "nope"])
    monkeypatch.setenv("HOMECLOUD_NO_AUTO_INSTALL", "1")
    with pytest.raises(SystemExit) as ei:
        cli.main()
    assert ei.value.code == 1
    assert "Bucket not found" in capsys.readouterr().err


def test_main_exit_zero_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    from homecloud_cli import cli

    monkeypatch.setattr(sys, "argv", ["homecloud", "--version"])
    monkeypatch.setenv("HOMECLOUD_NO_AUTO_INSTALL", "1")
    # Success path returns normally (process exit status 0) — must not raise.
    cli.main()


def test_cli_no_args_from_terminal_does_not_auto_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from homecloud_cli import bootstrap
    from homecloud_cli.cli import main

    called = {"install": False}

    monkeypatch.setattr(sys, "argv", ["homecloud-windows-amd64.exe"])
    monkeypatch.setattr(bootstrap, "is_standalone", lambda: True)
    monkeypatch.setattr(bootstrap.os, "name", "nt")
    monkeypatch.setattr(bootstrap, "is_running_installed_copy", lambda: False)
    monkeypatch.setattr(bootstrap, "parent_is_explorer", lambda: False)
    monkeypatch.delenv("HOMECLOUD_NO_AUTO_INSTALL", raising=False)
    monkeypatch.setattr(
        bootstrap,
        "install_from_running_binary",
        lambda **_: called.__setitem__("install", True),
    )

    with pytest.raises(SystemExit) as ei:
        main()
    assert ei.value.code == 0
    assert called["install"] is False


def test_configure_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    cred_file = tmp_path / "credentials"
    import_file = tmp_path / "import.json"
    import_file.write_text(
        json.dumps(
            {
                "version": 1,
                "access_key_id": "HCAKIMPORT",
                "secret_access_key": "secret",
                "default_account_id": "acc-1",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    result = runner.invoke(app, ["configure", "import", str(import_file)])
    assert result.exit_code == 0, result.stdout

    saved = json.loads(cred_file.read_text(encoding="utf-8"))
    profile = saved["profiles"]["default"]
    assert profile["access_key_id"] == "HCAKIMPORT"
    assert profile["secret_access_key"] == "secret"
    assert "apex" not in profile
    assert "default_account_id" not in profile


def test_mq_send_delegates_to_sdk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "default_account_id": "acc-1",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    captured: dict[str, str] = {}

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            request = httpx.Request(method, url, headers=kwargs.get("headers"), json=kwargs.get("json"))
            captured["method"] = request.method
            captured["path"] = request.url.path
            return httpx.Response(200, json={"message_id": "msg-1"})

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["mq", "send", "demo-queue", "--body", '{"hello":"world"}', "--output", "json"],
    )
    assert result.exit_code == 0, result.stdout
    assert captured["method"] == "POST"
    assert captured["path"] == "/acc-1/demo-queue/messages"


def test_cli_secrets_create(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, object]] = []

    class FakeSecrets:
        def create(
            self,
            name: str,
            values: dict[str, str] | str | None = None,
            *,
            description: str | None = None,
            format: str | None = None,
            **fields: str,
        ) -> dict[str, object]:
            calls.append(
                (
                    "create",
                    {
                        "name": name,
                        "values": values,
                        "description": description,
                        "fields": fields,
                    },
                )
            )
            return {"name": name, "status": "active", "description": description}

    class FakeClient:
        secrets = FakeSecrets()

    monkeypatch.setattr("homecloud_cli.cli._client", lambda *args, **kwargs: FakeClient())

    empty = runner.invoke(app, ["secrets", "create", "demo", "--output", "json"])
    assert empty.exit_code == 0, empty.stdout
    assert calls[0][1]["name"] == "demo"
    assert calls[0][1]["values"] is None

    seeded = runner.invoke(
        app,
        ["secrets", "create", "demo", "API_KEY=test", "DB_HOST=db", "-d", "prod", "--output", "json"],
    )
    assert seeded.exit_code == 0, seeded.stdout
    assert calls[1][1]["values"] == {"API_KEY": "test", "DB_HOST": "db"}
    assert calls[1][1]["description"] == "prod"

    env_file = tmp_path / "seed.env"
    env_file.write_text("TOKEN=abc", encoding="utf-8")
    from_file = runner.invoke(
        app,
        ["secrets", "create", "demo", "--format", "env", "--file", str(env_file), "--output", "json"],
    )
    assert from_file.exit_code == 0, from_file.stdout
    assert calls[2][1]["values"] == {"TOKEN": "abc"}


def test_secrets_get_keys_and_put_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "default_account_id": "acc-1",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    captured: dict = {}

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, url, **kwargs):
            import httpx

            request = httpx.Request(method, url)
            captured["method"] = method
            captured["path"] = request.url.path
            captured["params"] = kwargs.get("params")
            captured["json"] = kwargs.get("json")
            if method == "GET":
                return httpx.Response(
                    200,
                    json={"name": "demo", "version": 2, "values": {"API_KEY": "x"}},
                )
            return httpx.Response(200, json={"name": "demo", "version": 3})

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    get_result = runner.invoke(app, ["secrets", "get", "demo", "--key", "API_KEY", "--format", "env"])
    assert get_result.exit_code == 0, get_result.stdout
    assert captured["params"] == {"keys": ["API_KEY"]}
    assert "API_KEY=x" in get_result.stdout

    put_file = tmp_path / "patch.env"
    put_file.write_text("API_KEY=rotated\n", encoding="utf-8")
    put_result = runner.invoke(
        app,
        ["secrets", "put", "demo", "--merge", "--format", "env", "--file", str(put_file), "--output", "json"],
    )
    assert put_result.exit_code == 0, put_result.stdout
    assert captured["json"]["mode"] == "merge"
    assert captured["json"]["values"]["API_KEY"] == "rotated"

    set_result = runner.invoke(app, ["secrets", "set", "demo", "DB_HOST=db", "--output", "json"])
    assert set_result.exit_code == 0, set_result.stdout
    assert captured["json"]["mode"] == "merge"
    assert captured["json"]["values"]["DB_HOST"] == "db"


def test_secrets_get_format_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "default_account_id": "acc-1",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    captured: dict[str, str] = {}

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            request = httpx.Request(method, url, headers=kwargs.get("headers"), json=kwargs.get("json"))
            captured["method"] = request.method
            captured["path"] = request.url.path
            return httpx.Response(
                200,
                json={"name": "demo", "version": 1, "values": {"TOKEN": "abc", "URL": "x"}},
            )

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(app, ["secrets", "get", "demo", "--format", "env"])
    assert result.exit_code == 0, result.stdout
    assert captured["method"] == "GET"
    assert captured["path"] == "/acc-1/secrets/demo/value"
    assert "TOKEN=abc" in result.stdout
    assert "URL=x" in result.stdout


def test_secrets_put_from_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "default_account_id": "acc-1",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    env_file = tmp_path / "demo.env"
    env_file.write_text("TOKEN=abc\n", encoding="utf-8")
    captured: dict[str, object] = {}

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            request = httpx.Request(method, url, headers=kwargs.get("headers"), json=kwargs.get("json"))
            captured["method"] = request.method
            captured["path"] = request.url.path
            captured["json"] = kwargs.get("json")
            return httpx.Response(200, json={"name": "demo", "version": 2})

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["secrets", "put", "demo", "--format", "env", "--file", str(env_file), "--output", "json"],
    )
    assert result.exit_code == 0, result.stdout
    assert captured["method"] == "PUT"
    assert captured["path"] == "/acc-1/secrets/demo/value"
    assert captured["json"] == {"values": {"TOKEN": "abc"}}


def test_mq_send_batch_array(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "default_account_id": "acc-1",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    captured: dict[str, object] = {}

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            request = httpx.Request(method, url, headers=kwargs.get("headers"), json=kwargs.get("json"))
            captured["method"] = request.method
            captured["path"] = request.url.path
            captured["json"] = kwargs.get("json")
            return httpx.Response(
                200,
                json={"successful": [{"id": "0", "sequence": 1, "stream": "s", "subject": "s"}], "failed": []},
            )

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["mq", "send", "demo-queue", "--body", '[{"hello":"a"},{"hello":"b"}]', "--output", "json"],
    )
    assert result.exit_code == 0, result.stdout
    assert captured["method"] == "POST"
    assert captured["path"] == "/acc-1/demo-queue/messages/batch"
    assert isinstance(captured["json"], dict)
    assert len(captured["json"]["entries"]) == 2  # type: ignore[index]


def test_mq_send_batch_over_limit(runner: CliRunner) -> None:
    body = json.dumps([{"i": i} for i in range(11)])
    result = runner.invoke(app, ["mq", "send", "q", "--body", body])
    assert result.exit_code != 0
    combined = result.stdout + result.stderr
    assert "10" in combined


def test_mq_send_powershell_mangled_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "default_account_id": "acc-1",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    captured: dict[str, object] = {}

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            captured["json"] = kwargs.get("json")
            return httpx.Response(200, json={"message_id": "msg-1"})

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["mq", "send", "demo-queue", "--body", "{hello:world}", "--output", "json"],
    )
    assert result.exit_code == 0, result.stdout
    assert captured["json"] == {"body": '{"hello": "world"}'}


def test_mq_send_invalid_json_shows_helpful_error(runner: CliRunner) -> None:
    result = runner.invoke(app, ["mq", "send", "q", "--body", "not-json"])
    assert result.exit_code == 1
    combined = result.stdout + result.stderr
    assert "Invalid JSON in --body" in combined
    assert "PowerShell" in combined


def test_mq_send_unknown_queue_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "holab.abrdns.com",
                        "default_account_id": "acc-1",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            return _httpx_response(method, url, 404, json={"detail": "Queue not found"})

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["mq", "send", "no-such-queue", "--body", '{"hello":"world"}'],
    )
    assert result.exit_code == 1
    assert "Queue 'no-such-queue' not found" in (result.stdout + result.stderr)


def test_login_sends_username(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    captured: dict[str, object] = {}

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if method == "POST" and "auth/login" in url:
                captured["json"] = kwargs.get("json")
            return httpx.Response(200, json={"access_token": "tok-1"})

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["login", "--account", "default", "--username", "alice", "--password", "secret123"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert captured["json"] == {
        "account": "default",
        "username": "alice",
        "password": "secret123",
    }


def test_login_mfa_prompt_completes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))
    calls: list[dict[str, object]] = []

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            body = kwargs.get("json") or {}
            calls.append({"method": method, "url": url, "json": body})
            if method == "GET" and url.rstrip("/").endswith("accounts"):
                return _httpx_response(method, url, 200, json={"items": []})
            if method == "POST" and "auth/login" in url and "mfa_token" not in body:
                return _httpx_response(
                    method,
                    url,
                    403,
                    json={
                        "error": {
                            "code": "MFA_REQUIRED",
                            "message": "Second factor required",
                            "details": {
                                "mfa_token": "pending-token",
                                "methods": ["totp"],
                            },
                        }
                    },
                )
            if method == "POST" and "auth/login" in url and body.get("mfa_token"):
                return _httpx_response(method, url, 200, json={"access_token": "tok-mfa"})
            return _httpx_response(method, url, 500, json={"detail": "unexpected"})

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["login", "--account", "default", "--username", "alice", "--password", "secret123"],
        input="654321\n",
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert any(c["json"].get("mfa_token") == "pending-token" for c in calls)
    assert any(c["json"].get("mfa_code") == "654321" for c in calls)


def test_select_mfa_method_prefers_totp_when_both(monkeypatch: pytest.MonkeyPatch) -> None:
    from homecloud_cli.prompts import select_mfa_method

    monkeypatch.setattr("homecloud_cli.prompts.is_interactive", lambda: False)
    choice = select_mfa_method(
        ["totp", "passkey"],
        passkeys=[{"id": "1", "nickname": "YubiKey"}],
    )
    assert choice == "totp"


def test_mfa_resolver_prefer_browser() -> None:
    from homecloud_core.mfa import MfaResolver, PreferBrowserLogin

    resolver = MfaResolver(
        interactive=True,
        choose_method=lambda _m, _p: "browser",
    )
    try:
        resolver.obtain_code(
            methods=["totp", "passkey"],
            allow_browser_switch=True,
            mfa_token="pending-xyz",
        )
        raise AssertionError("expected PreferBrowserLogin")
    except PreferBrowserLogin as exc:
        assert exc.mfa_token == "pending-xyz"


def test_login_mfa_code_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))
    captured: dict[str, object] = {}

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if method == "POST" and "auth/login" in url:
                captured["json"] = kwargs.get("json")
            return httpx.Response(200, json={"access_token": "tok-1"})

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        [
            "login",
            "--account",
            "default",
            "--username",
            "alice",
            "--password",
            "secret123",
            "--mfa-code",
            "111222",
        ],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert captured["json"] == {
        "account": "default",
        "username": "alice",
        "password": "secret123",
        "mfa_code": "111222",
    }


def test_login_browser_poll(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("homecloud_core.context.webbrowser.open", lambda *_a, **_k: True)
    polls = {"n": 0}

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if method == "GET" and url.rstrip("/").endswith("accounts"):
                return httpx.Response(200, json={"items": []})
            if method == "POST" and url.rstrip("/").endswith("auth/cli/session"):
                return httpx.Response(
                    200,
                    json={
                        "session_id": "sess-1",
                        "verification_uri": "https://console.example.test/auth/cli?session=sess-1",
                        "expires_in": 60,
                        "interval": 1,
                    },
                )
            if method == "GET" and "auth/cli/session/sess-1" in url:
                polls["n"] += 1
                if polls["n"] == 1:
                    return httpx.Response(200, json={"status": "pending"})
                return httpx.Response(
                    200,
                    json={"status": "complete", "access_token": "tok-browser"},
                )
            return httpx.Response(500, json={"detail": "unexpected"})

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(app, ["login", "--browser"])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert "Logged in" in (result.stdout + result.stderr)
    assert polls["n"] >= 2


def test_so_sync_uploads_new_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    local = tmp_path / "dist"
    local.mkdir()
    (local / "index.html").write_text("<html></html>", encoding="utf-8")

    calls: list[tuple[str, str]] = []

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if "/access-key/whoami" in url:
                return httpx.Response(
                    200,
                    json={"account_id": "acc-1", "account_short_id": "acct"},
                )
            if method == "GET" and "/objects" in url and "multipart" not in url:
                return httpx.Response(
                    200,
                    json={"items": [], "total": 0, "pages": 1, "page": 1, "page_size": 100},
                )
            if method == "POST" and "/objects" in url:
                calls.append(("upload", kwargs.get("data", {}).get("key", "")))
                return httpx.Response(201, json={"key": "index.html"})
            return httpx.Response(404)

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["so", "sync", str(local), "so://my-bucket/", "--output", "json"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert ("upload", "index.html") in calls


def test_so_sync_overwrites_same_size_by_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    local = tmp_path / "dist"
    local.mkdir()
    content = b"<html>v2</html>"
    (local / "index.html").write_bytes(content)

    uploads: list[str] = []

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if "/access-key/whoami" in url:
                return httpx.Response(
                    200,
                    json={"account_id": "acc-1", "account_short_id": "acct"},
                )
            if method == "GET" and "/objects" in url and "multipart" not in url:
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {"key": "index.html", "size": len(content), "is_dir": False}
                        ],
                        "total": 1,
                        "pages": 1,
                        "page": 1,
                        "page_size": 100,
                    },
                )
            if method == "POST" and "/objects" in url:
                uploads.append(kwargs.get("data", {}).get("key", ""))
                return httpx.Response(201, json={"key": "index.html"})
            return httpx.Response(404)

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["so", "sync", str(local), "so://my-bucket/", "--output", "json"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert uploads == ["index.html"]
    summary = json.loads(result.stdout)
    assert summary["uploaded"] == 1
    assert summary["skipped"] == 0


def test_so_sync_skip_same_size_when_flag_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    local = tmp_path / "dist"
    local.mkdir()
    content = b"<html>same</html>"
    (local / "index.html").write_bytes(content)

    uploads: list[str] = []

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if "/access-key/whoami" in url:
                return httpx.Response(
                    200,
                    json={"account_id": "acc-1", "account_short_id": "acct"},
                )
            if method == "GET" and "/objects" in url and "multipart" not in url:
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {"key": "index.html", "size": len(content), "is_dir": False}
                        ],
                        "total": 1,
                        "pages": 1,
                        "page": 1,
                        "page_size": 100,
                    },
                )
            if method == "POST" and "/objects" in url:
                uploads.append(kwargs.get("data", {}).get("key", ""))
                return httpx.Response(201, json={"key": "index.html"})
            return httpx.Response(404)

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["so", "sync", str(local), "so://my-bucket/", "--skip", "--output", "json"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert uploads == []
    summary = json.loads(result.stdout)
    assert summary["uploaded"] == 0
    assert summary["skipped"] == 1


def test_so_sync_downloads_remote_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    local = tmp_path / "site"

    class MockStreamResponse:
        status_code = 200

        @property
        def is_success(self) -> bool:
            return True

        def iter_bytes(self, chunk_size: int = 1024) -> bytes:
            yield b"<html></html>"

        def read(self) -> bytes:
            return b""

        def close(self) -> None:
            return None

    class MockStreamContext:
        def __init__(self, response: MockStreamResponse):
            self._response = response

        def __enter__(self) -> MockStreamResponse:
            return self._response

        def __exit__(self, *args) -> bool:
            return False

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if "/access-key/whoami" in url:
                return httpx.Response(
                    200,
                    json={"account_id": "acc-1", "account_short_id": "acct"},
                )
            if method == "GET" and url.endswith("/objects") or (
                method == "GET" and "/objects?" in url
            ):
                return httpx.Response(
                    200,
                    json={
                        "items": [{"key": "index.html", "size": 13, "is_dir": False}],
                        "total": 1,
                        "pages": 1,
                        "page": 1,
                        "page_size": 100,
                    },
                )
            return httpx.Response(404)

        def stream(self, method: str, url: str, **kwargs):
            if method == "GET" and "/objects/index.html" in url:
                return MockStreamContext(MockStreamResponse())
            return MockStreamContext(
                type(
                    "Err",
                    (),
                    {
                        "status_code": 404,
                        "is_success": property(lambda self: False),
                        "iter_bytes": lambda self, chunk_size=1024: iter(()),
                        "read": lambda self: b"not found",
                        "close": lambda self: None,
                    },
                )()
            )

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        ["so", "sync", "so://docs/", str(local), "--output", "json"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert (local / "index.html").read_text(encoding="utf-8") == "<html></html>"


def test_so_sync_downloads_object_key_with_spaces(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    local = tmp_path / "local-dir"
    object_key = "watch/spider noir/1/file.mkv"
    downloaded_urls: list[str] = []

    class MockStreamResponse:
        status_code = 200

        @property
        def is_success(self) -> bool:
            return True

        def iter_bytes(self, chunk_size: int = 1024) -> bytes:
            yield b"video-bytes"

        def read(self) -> bytes:
            return b""

        def close(self) -> None:
            return None

    class MockStreamContext:
        def __init__(self, response: MockStreamResponse):
            self._response = response

        def __enter__(self) -> MockStreamResponse:
            return self._response

        def __exit__(self, *args) -> bool:
            return False

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if "/access-key/whoami" in url:
                return httpx.Response(
                    200,
                    json={"account_id": "acc-1", "account_short_id": "acct"},
                )
            if method == "GET" and "/objects/watch/spider%20noir/1/file.mkv/metadata" in url:
                return httpx.Response(
                    200,
                    json={"key": object_key, "size": 11, "metadata": {}, "tags": {}},
                )
            if method == "GET" and "/objects" in url and "multipart" not in url:
                return httpx.Response(
                    200,
                    json={
                        "items": [],
                        "total": 0,
                        "pages": 1,
                        "page": 1,
                        "page_size": 100,
                    },
                )
            return httpx.Response(404)

        def stream(self, method: str, url: str, **kwargs):
            downloaded_urls.append(url)
            if method == "GET" and "/objects/watch/spider%20noir/1/file.mkv" in url:
                return MockStreamContext(MockStreamResponse())
            return MockStreamContext(
                type(
                    "Err",
                    (),
                    {
                        "status_code": 404,
                        "is_success": property(lambda self: False),
                        "iter_bytes": lambda self, chunk_size=1024: iter(()),
                        "read": lambda self: b"not found",
                        "close": lambda self: None,
                    },
                )()
            )

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        [
            "so",
            "sync",
            f"so://my-bucket/{object_key}",
            str(local),
            "--output",
            "json",
        ],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert downloaded_urls
    assert "%20" in downloaded_urls[0]
    assert (local / "file.mkv").read_bytes() == b"video-bytes"
    summary = json.loads(result.stdout)
    assert summary["downloaded"] == 1


def test_so_sync_rejects_two_local_paths(
    runner: CliRunner,
) -> None:
    result = runner.invoke(app, ["so", "sync", "./a", "./b"])
    assert result.exit_code != 0
    assert "so://" in result.stderr or "so://" in result.stdout


def test_so_rm_recursive_deletes_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    deleted: list[str] = []

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if "/access-key/whoami" in url:
                return httpx.Response(
                    200,
                    json={"account_id": "acc-1", "account_short_id": "acct"},
                )
            if method == "GET" and "/objects" in url:
                return httpx.Response(
                    200,
                    json={
                        "items": [{"key": "a.txt", "size": 1, "is_dir": False}],
                        "total": 1,
                        "pages": 1,
                        "page": 1,
                        "page_size": 100,
                    },
                )
            if method == "DELETE":
                deleted.append(url)
                return httpx.Response(204)
            return httpx.Response(404)

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(app, ["so", "rm", "so://my-bucket/", "--recursive"])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert len(deleted) == 1
    assert deleted[0].endswith("/objects/a.txt")


def test_so_cp_downloads_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 2,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "apex": "example.test",
                        "access_key_id": "HCAK1",
                        "secret_access_key": "secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))

    local = tmp_path / "out.bin"
    object_key = "watch/spider noir/1/file.mkv"
    downloaded_urls: list[str] = []

    class MockStreamResponse:
        status_code = 200

        @property
        def is_success(self) -> bool:
            return True

        def iter_bytes(self, chunk_size: int = 1024) -> bytes:
            yield b"cp-bytes"

        def read(self) -> bytes:
            return b""

        def close(self) -> None:
            return None

    class MockStreamContext:
        def __init__(self, response: MockStreamResponse):
            self._response = response

        def __enter__(self) -> MockStreamResponse:
            return self._response

        def __exit__(self, *args) -> bool:
            return False

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if "/access-key/whoami" in url:
                return httpx.Response(
                    200,
                    json={"account_id": "acc-1", "account_short_id": "acct"},
                )
            if method == "GET" and "/objects/watch/spider%20noir/1/file.mkv/metadata" in url:
                return httpx.Response(
                    200,
                    json={"key": object_key, "size": 8, "metadata": {}, "tags": {}},
                )
            return httpx.Response(404)

        def stream(self, method: str, url: str, **kwargs):
            downloaded_urls.append(url)
            if method == "GET" and "/objects/watch/spider%20noir/1/file.mkv" in url:
                return MockStreamContext(MockStreamResponse())
            return MockStreamContext(
                type(
                    "Err",
                    (),
                    {
                        "status_code": 404,
                        "is_success": property(lambda self: False),
                        "iter_bytes": lambda self, chunk_size=1024: iter(()),
                        "read": lambda self: b"not found",
                        "close": lambda self: None,
                    },
                )()
            )

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        [
            "so",
            "cp",
            f"so://my-bucket/{object_key}",
            str(local),
            "--output",
            "json",
        ],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert local.read_bytes() == b"cp-bytes"
    assert downloaded_urls
    assert "%20" in downloaded_urls[0]


def test_inline_access_key_flags_without_credentials_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("HOMECLOUD_CREDENTIALS_FILE", raising=False)
    monkeypatch.delenv("HOMECLOUD_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("HOMECLOUD_SECRET_ACCESS_KEY", raising=False)

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method: str, url: str, **kwargs):
            if "/access-key/whoami" in url:
                return httpx.Response(
                    200,
                    json={"account_id": "acc-1", "account_short_id": "acct"},
                )
            if method == "GET" and "/objects" in url:
                return httpx.Response(
                    200,
                    json={"items": [], "total": 0, "pages": 1, "page": 1, "page_size": 100},
                )
            return httpx.Response(404)

    monkeypatch.setattr("homecloud_core.transport.httpx.Client", MockHttpClient)

    result = runner.invoke(
        app,
        [
            "--access-key-id",
            "HCAKINLINE",
            "--secret-access-key",
            "inline-secret",
            "so",
            "ls",
            "my-bucket",
        ],
    )
    assert result.exit_code == 0, result.stdout + result.stderr


def test_main_managed_error_has_no_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from homecloud_cli import cli as cli_mod
    from homecloud_core.errors import HomeCloudError

    def boom(*_args: object, **_kwargs: object) -> None:
        raise HomeCloudError("not configured")

    monkeypatch.setattr(cli_mod, "app", boom)
    with pytest.raises(SystemExit) as exited:
        cli_mod.main()
    assert exited.value.code == 1
    captured = capsys.readouterr()
    assert "not configured" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out


def test_main_unexpected_error_has_no_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from homecloud_cli import cli as cli_mod

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.delenv("HOMECLOUD_DEBUG", raising=False)
    monkeypatch.setattr(cli_mod, "app", boom)
    with pytest.raises(SystemExit) as exited:
        cli_mod.main()
    assert exited.value.code == 1
    captured = capsys.readouterr()
    assert "Unexpected error: boom" in captured.err
    assert "Traceback" not in captured.err


def test_handle_error_cancelled_is_quiet(capsys: pytest.CaptureFixture[str]) -> None:
    from homecloud_cli.cli import _handle_error
    from homecloud_core.errors import HomeCloudError

    with pytest.raises(typer.Exit) as exited:
        _handle_error(HomeCloudError("Cancelled"))
    assert exited.value.exit_code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "Traceback" not in captured.out


def test_handle_error_prints_message_only(capsys: pytest.CaptureFixture[str]) -> None:
    from homecloud_cli.cli import _handle_error
    from homecloud_core.errors import HomeCloudError

    with pytest.raises(typer.Exit) as exited:
        _handle_error(HomeCloudError("Bucket not found"))
    assert exited.value.exit_code == 1
    captured = capsys.readouterr()
    assert "Bucket not found" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out


def test_ir_get_login_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 1,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "access_key_id": "HCAKTEST",
                        "secret_access_key": "super-secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.delenv("HOMECLOUD_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("HOMECLOUD_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.delenv("HC_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("HC_SECRET_ACCESS_KEY", raising=False)

    result = runner.invoke(app, ["ir", "get-login-password"])
    assert result.exit_code == 0
    assert result.stdout.strip() == "super-secret"


def test_ir_login_runs_docker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    from homecloud_cli import cli as cli_mod

    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 1,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "access_key_id": "HCAKTEST",
                        "secret_access_key": "super-secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.delenv("HOMECLOUD_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("HOMECLOUD_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.delenv("HC_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("HC_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.setattr(cli_mod.shutil, "which", lambda _name: "/usr/bin/docker")

    calls: list[dict[str, object]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> object:
        calls.append({"cmd": cmd, "input": kwargs.get("input")})

        class _Proc:
            returncode = 0
            stdout = "Login Succeeded\n"
            stderr = ""

        return _Proc()

    monkeypatch.setattr(cli_mod.subprocess, "run", fake_run)

    result = runner.invoke(app, ["ir", "login"])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert calls
    assert calls[0]["cmd"] == [
        "/usr/bin/docker",
        "login",
        "ir.holab.abrdns.com",
        "--username",
        "HCAKTEST",
        "--password-stdin",
    ]
    assert calls[0]["input"] == "super-secret"
    assert "Login Succeeded" in result.stdout


def test_cli_tasks_help(runner: CliRunner) -> None:
    result = runner.invoke(app, ["tasks", "--help"])
    assert result.exit_code == 0
    for name in (
        "search",
        "list",
        "mine",
        "schema",
        "create",
        "update",
        "assign-me",
        "comment",
        "activity",
        "archive",
        "share",
    ):
        assert name in result.stdout


def test_ensure_utf8_stdio_reconfigures(monkeypatch: pytest.MonkeyPatch) -> None:
    from homecloud_cli import cli as cli_mod

    calls: list[dict[str, object]] = []

    class FakeStream:
        def reconfigure(self, **kwargs: object) -> None:
            calls.append(kwargs)

    monkeypatch.setattr(cli_mod.sys, "stdout", FakeStream())
    monkeypatch.setattr(cli_mod.sys, "stderr", FakeStream())
    cli_mod._ensure_utf8_stdio()
    assert calls == [
        {"encoding": "utf-8", "errors": "replace"},
        {"encoding": "utf-8", "errors": "replace"},
    ]


def test_cli_diagrams_help(runner: CliRunner) -> None:
    result = runner.invoke(app, ["diagrams", "--help"])
    assert result.exit_code == 0
    assert "list" in result.stdout
    assert "create" in result.stdout
    assert "patch" in result.stdout


def test_parse_due_at_relative() -> None:
    from homecloud_cli.tasks_cmd import parse_due_at

    assert parse_due_at(None) is None
    assert parse_due_at("today") is not None
    assert parse_due_at("+3d") is not None
    assert parse_due_at("2026-10-20T12:00:00Z") == "2026-10-20T12:00:00Z"


def test_map_jira_issue() -> None:
    from homecloud_cli.tasks_cmd import map_jira_issue

    mapping = {
        "status": {"To Do": "open", "Done": "done"},
        "type": {"Story": "task"},
        "priority": {"High": "p2"},
        "fields": {"customfield_10001": "story_points"},
    }
    issue = {
        "key": "PROJ-1",
        "fields": {
            "summary": "Hello",
            "status": {"name": "To Do"},
            "issuetype": {"name": "Story"},
            "priority": {"name": "High"},
            "customfield_10001": 5,
            "parent": {"key": "PROJ-0"},
        },
    }
    out = map_jira_issue(issue, mapping)
    assert out["external_id"] == "jira:PROJ-1"
    assert out["title"] == "Hello"
    assert out["status"] == "open"
    assert out["type"] == "task"
    assert out["priority"] == "p2"
    assert out["custom_fields"]["story_points"] == 5
    assert out["parent_external_id"] == "jira:PROJ-0"


def test_cli_tasks_and_diagrams_crud(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    calls: list[tuple[str, object]] = []

    class FakeTasks:
        def list(self, **kwargs: object) -> list[dict[str, object]]:
            calls.append(("tasks.list", kwargs))
            return self.list_page(**kwargs).get("items", [])

        def list_page(self, **kwargs: object) -> dict[str, object]:
            calls.append(("tasks.list_page", kwargs))
            return {
                "items": [
                    {
                        "key": "TASK-1",
                        "title": "Rotate cert",
                        "type": "task",
                        "status": "open",
                        "priority": "p3",
                        "assignee": {"username": "alice"},
                        "labels": [{"name": "ops"}],
                    }
                ],
                "total": 1,
                "next_cursor": None,
            }

        def list_all(self, **kwargs: object) -> list[dict[str, object]]:
            calls.append(("tasks.list_all", kwargs))
            return self.list(**kwargs)

        def search(self, query: str = "", **kwargs: object) -> list[dict[str, object]]:
            calls.append(("tasks.search", {"q": query, **kwargs}))
            return self.list(q=query, **kwargs)

        def upsert_by_external(self, external_id: str, **kwargs: object) -> dict[str, object]:
            calls.append(("tasks.upsert_by_external", {"external_id": external_id, **kwargs}))
            return {"key": "TASK-99", "external_id": external_id, "title": kwargs.get("title")}

        def bulk_delete(self, keys: list[str]) -> dict[str, object]:
            calls.append(("tasks.bulk_delete", {"keys": keys}))
            return {"created": len(keys), "failed": 0, "results": []}

        def link_relation(self, key: str, to_key: str, relation_type: str) -> dict[str, object]:
            calls.append(
                ("tasks.link_relation", {"key": key, "to_key": to_key, "relation_type": relation_type})
            )
            return {"id": "rel-1", "from_key": key, "to_key": to_key, "relation_type": relation_type}

        def list_relations(self, key: str) -> list[dict[str, object]]:
            calls.append(("tasks.list_relations", {"key": key}))
            return [{"id": "rel-1", "relation_type": "blocks", "from_key": key, "to_key": "TASK-2"}]

        def unlink_relation(self, key: str, relation_id: str) -> None:
            calls.append(("tasks.unlink_relation", {"key": key, "relation_id": relation_id}))

        def get(self, key: str, *, mark_seen: bool = True) -> dict[str, object]:
            calls.append(("tasks.get", {"key": key, "mark_seen": mark_seen}))
            return {"key": key, "title": "Rotate cert", "status": "open"}

        def schema(self) -> dict[str, object]:
            calls.append(("tasks.schema", None))
            return {"types": ["task"], "statuses": ["open"], "priorities": ["p3"], "transitions": {}}

        def create(self, title: str, **kwargs: object) -> dict[str, object]:
            calls.append(("tasks.create", {"title": title, **kwargs}))
            return {"key": "TASK-2", "title": title, "status": kwargs.get("status") or "open"}

        def update(self, key: str, **kwargs: object) -> dict[str, object]:
            calls.append(("tasks.update", {"key": key, **kwargs}))
            return {"key": key, "status": kwargs.get("status", "open")}

        def assign_me(self, key: str, *, status: str | None = None) -> dict[str, object]:
            calls.append(("tasks.assign_me", {"key": key, "status": status}))
            return {"key": key, "status": status or "open"}

        def comment(self, key: str, body: str, **kwargs: object) -> dict[str, object]:
            calls.append(("tasks.comment", {"key": key, "body": body}))
            return {"key": key, "comment_id": "c1"}

        def activity(self, key: str) -> list[dict[str, object]]:
            return [{"event_type": "commented", "created_at": "t", "actor": {"username": "a"}, "payload": {"body": "hi"}}]

    class FakeDiagrams:
        def list(self) -> list[dict[str, object]]:
            calls.append(("diagrams.list", None))
            return [{"id": "d1", "name": "Plan", "revision": 1, "node_count": 0, "edge_count": 0}]

        def get(self, diagram_id: str) -> dict[str, object]:
            calls.append(("diagrams.get", diagram_id))
            return {"id": diagram_id, "name": "Plan", "document": {"nodes": []}}

        def create(self, name: str, **kwargs: object) -> dict[str, object]:
            calls.append(("diagrams.create", {"name": name, **kwargs}))
            return {"id": "d2", "name": name, "revision": 1}

        def update(self, diagram_id: str, **kwargs: object) -> dict[str, object]:
            calls.append(("diagrams.update", {"id": diagram_id, **kwargs}))
            return {"id": diagram_id, "name": kwargs.get("name") or "Plan", "revision": 2}

    class FakeClient:
        tasks = FakeTasks()
        diagrams = FakeDiagrams()

    monkeypatch.setattr("homecloud_cli.cli._client", lambda *args, **kwargs: FakeClient())

    listed = runner.invoke(app, ["tasks", "list", "--status", "open", "--output", "json"])
    assert listed.exit_code == 0, listed.stdout
    assert "TASK-1" in listed.stdout

    searched = runner.invoke(app, ["tasks", "search", "cert", "@alice", "--output", "json"])
    assert searched.exit_code == 0, searched.stdout

    schema = runner.invoke(app, ["tasks", "schema", "--output", "json"])
    assert schema.exit_code == 0, schema.stdout
    assert "open" in schema.stdout

    created = runner.invoke(
        app,
        [
            "tasks",
            "create",
            "Ship CLI",
            "--type",
            "change",
            "--status",
            "in_progress",
            "--assignee",
            "alice",
            "--priority",
            "p2",
            "--output",
            "json",
        ],
    )
    assert created.exit_code == 0, created.stdout
    assert ("tasks.create",) == (calls[-1][0],) or any(c[0] == "tasks.create" for c in calls)

    peeked = runner.invoke(app, ["tasks", "get", "TASK-1", "--no-mark-seen", "--output", "json"])
    assert peeked.exit_code == 0, peeked.stdout
    assert any(c[0] == "tasks.get" and c[1].get("mark_seen") is False for c in calls)

    patched = runner.invoke(
        app,
        ["tasks", "update", "TASK-2", "--status", "in_progress", "--assign-me", "--output", "json"],
    )
    assert patched.exit_code == 0, patched.stdout

    assigned = runner.invoke(app, ["tasks", "assign-me", "TASK-2", "--status", "waiting", "--output", "json"])
    assert assigned.exit_code == 0, assigned.stdout

    commented = runner.invoke(app, ["tasks", "comment", "TASK-2", "shipped", "--output", "json"])
    assert commented.exit_code == 0, commented.stdout

    dlist = runner.invoke(app, ["diagrams", "list", "--output", "json"])
    assert dlist.exit_code == 0, dlist.stdout

    assert any(c[0] in {"tasks.search", "tasks.list", "tasks.list_page"} for c in calls)
    assert any(c[0] == "tasks.create" and isinstance(c[1], dict) and c[1].get("assignees") == ["alice"] for c in calls)
    assert any(c[0] == "tasks.update" and isinstance(c[1], dict) and c[1].get("assignees") == ["me"] for c in calls)

    limited = runner.invoke(app, ["tasks", "list", "--limit", "10", "--sort", "-sequence", "--output", "json"])
    assert limited.exit_code == 0, limited.stdout
    assert any(c[0] == "tasks.list_page" and c[1].get("limit") == 10 for c in calls)

    upserted = runner.invoke(
        app,
        ["tasks", "upsert", "--external-id", "jira-1", "--title", "Imported", "--output", "json"],
    )
    assert upserted.exit_code == 0, upserted.stdout
    assert any(c[0] == "tasks.upsert_by_external" for c in calls)

    dry = runner.invoke(
        app,
        ["tasks", "create", "Dry", "--external-id", "x1", "--dry-run", "--output", "json"],
    )
    assert dry.exit_code == 0, dry.stdout
    assert "create" in dry.stdout

    jsonl = runner.invoke(
        app,
        ["tasks", "list", "--output", "jsonl", "--fields", "key,title,status"],
    )
    assert jsonl.exit_code == 0, jsonl.stdout
    assert "TASK-1" in jsonl.stdout

    relate = runner.invoke(
        app,
        ["tasks", "relate", "TASK-1", "--to", "TASK-2", "--type", "blocks", "--output", "json"],
    )
    assert relate.exit_code == 0, relate.stdout


def test_ir_login_print_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    cred_file = tmp_path / "credentials"
    cred_file.write_text(
        json.dumps(
            {
                "version": 1,
                "default_profile": "default",
                "profiles": {
                    "default": {
                        "access_key_id": "HCAKTEST",
                        "secret_access_key": "super-secret",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOMECLOUD_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.delenv("HOMECLOUD_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("HOMECLOUD_SECRET_ACCESS_KEY", raising=False)

    result = runner.invoke(app, ["ir", "login", "--print-only"])
    assert result.exit_code == 0
    assert "get-login-password" in result.stdout
    assert "HCAKTEST" in result.stdout
    assert "ir.holab.abrdns.com" in result.stdout


def test_normalize_priority() -> None:
    from homecloud_core.errors import HomeCloudError

    from homecloud_cli.tasks_cmd import normalize_priority

    assert normalize_priority(None) is None
    for raw, expected in {
        "p1": "p1",
        "P2": "p2",
        "3": "p3",
        "Low": "p4",
        "URGENT": "p1",
        "normal": "p3",
        "High": "p2",
        "קריטי": "p1",
        "גבוה": "p2",
        "בינוני": "p3",
        "נמוך": "p4",
    }.items():
        assert normalize_priority(raw) == expected
    with pytest.raises(HomeCloudError, match="accepted values"):
        normalize_priority("6")


def test_priority_labels_in_rows() -> None:
    from homecloud_cli.tasks_cmd import flatten_activity_row, flatten_task_row

    assert flatten_task_row({"key": "TASK-1", "priority": "p2"})["priority"] == "High (p2)"
    assert flatten_task_row({"key": "TASK-1", "priority": "p5"})["priority"] == "Lowest (p5)"
    # Tables show the bare task number, never TASK-n.
    assert flatten_task_row({"key": "TASK-1"})["key"] == "1"
    assert flatten_task_row({"key": "TASK-7", "sequence": 7})["key"] == "7"
    assert flatten_task_row({"key": "TASK-1"})["priority"] == ""
    row = flatten_activity_row(
        {"event_type": "priority_changed", "payload": {"from": "p3", "to": "p1"}}
    )
    assert row["summary"] == "priority: Medium (p3) -> Critical (p1)"


def test_cli_tasks_area_and_priority_options(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    class FakeTasks:
        def list(self, **kwargs: object) -> list[dict[str, object]]:
            calls.append(("list", kwargs))
            return [{"key": "TASK-1", "title": "t", "status": "open", "priority": "p2"}]

        def create(self, title: str, **kwargs: object) -> dict[str, object]:
            calls.append(("create", kwargs))
            return {"key": "TASK-2"}

        def update(self, key: str, **kwargs: object) -> dict[str, object]:
            calls.append(("update", kwargs))
            return {"key": key}

    class FakeClient:
        tasks = FakeTasks()

    monkeypatch.setattr("homecloud_cli.cli._client", lambda *args, **kwargs: FakeClient())

    listed = runner.invoke(app, ["tasks", "list", "--area", "a-1"])
    assert listed.exit_code == 0, listed.stdout
    assert calls[-1][1]["project_id"] == "a-1"
    assert "High (p2)" in listed.stdout

    created = runner.invoke(
        app, ["tasks", "create", "T", "--priority", "גבוה", "--area-id", "a-2", "--output", "json"]
    )
    assert created.exit_code == 0, created.stdout
    assert calls[-1][1]["priority"] == "p2"
    assert calls[-1][1]["project_id"] == "a-2"

    updated = runner.invoke(app, ["tasks", "update", "TASK-1", "--priority", "urgent", "--clear-area"])
    assert updated.exit_code == 0, updated.stdout
    assert calls[-1][1] == {"priority": "p1", "clear_project": True}

    both = runner.invoke(app, ["tasks", "update", "TASK-1", "--area", "a-3", "--clear-area"])
    assert both.exit_code != 0
    assert "--area-id" in both.output

    bad = runner.invoke(app, ["tasks", "update", "TASK-1", "--priority", "urgentish"])
    assert bad.exit_code != 0
    assert "accepted values" in bad.output
