"""CLI backfill: queues, secrets, diagrams, ir, fn, operations/audit/quotas."""

from __future__ import annotations

import json
from typing import Any

import pytest
import typer
from homecloud_cli.cli import app
from homecloud_cli.ops_cmd import register_ops_commands
from homecloud_core.errors import HomeCloudError
from typer.testing import CliRunner


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def rec(self, name: str, payload: Any = None) -> None:
        self.calls.append((name, payload))


def _patch_client(monkeypatch: pytest.MonkeyPatch, client: object) -> None:
    monkeypatch.setattr("homecloud_cli.cli._client", lambda *a, **k: client)


def test_queues_create_update_delete(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    rec = _Recorder()

    class Queues:
        def create(self, name: str, **kw: Any) -> dict[str, Any]:
            rec.rec("create", {"name": name, **kw})
            return {"name": name, "status": "active"}

        def update(self, name: str, **kw: Any) -> dict[str, Any]:
            rec.rec("update", {"name": name, **kw})
            return {"name": name}

        def delete(self, name: str) -> None:
            rec.rec("delete", name)

    class Client:
        queues = Queues()

    _patch_client(monkeypatch, Client())

    r = runner.invoke(
        app,
        ["queues", "create", "jobs", "--visibility-timeout", "45", "--max-receive-count", "3"],
    )
    assert r.exit_code == 0, r.output
    assert rec.calls[0] == (
        "create",
        {
            "name": "jobs",
            "max_message_size": None,
            "visibility_timeout_seconds": 45,
            "max_receive_count": 3,
            "message_retention_seconds": None,
            "project_id": None,
        },
    )

    r = runner.invoke(app, ["queues", "update", "jobs", "--message-retention", "3600"])
    assert r.exit_code == 0, r.output
    assert rec.calls[1][1]["message_retention_seconds"] == 3600

    # No --yes and declined prompt → no delete call.
    r = runner.invoke(app, ["queues", "delete", "jobs"], input="n\n")
    assert r.exit_code == 1
    assert not any(c[0] == "delete" for c in rec.calls)

    r = runner.invoke(app, ["queues", "delete", "jobs", "--yes"])
    assert r.exit_code == 0, r.output
    assert rec.calls[-1] == ("delete", "jobs")

    # Out-of-range value rejected by Typer.
    r = runner.invoke(app, ["queues", "create", "x", "--visibility-timeout", "0"])
    assert r.exit_code != 0


def test_secrets_list_describe_delete(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    rec = _Recorder()

    class Secrets:
        def list(self) -> list[dict[str, Any]]:
            return [{"name": "db", "status": "active", "version": 2}]

        def get_metadata(self, name: str) -> dict[str, Any]:
            rec.rec("meta", name)
            return {"name": name, "version": 2, "key_names": ["A"]}

        def delete(self, name: str) -> None:
            rec.rec("delete", name)

    class Client:
        secrets = Secrets()

    _patch_client(monkeypatch, Client())

    r = runner.invoke(app, ["secrets", "list", "--output", "json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)[0]["name"] == "db"

    r = runner.invoke(app, ["secrets", "describe", "db"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["key_names"] == ["A"]

    r = runner.invoke(app, ["secrets", "delete", "db"], input="n\n")
    assert r.exit_code == 1
    assert rec.calls == [("meta", "db")]

    r = runner.invoke(app, ["secrets", "delete", "db", "-y"])
    assert r.exit_code == 0, r.output
    assert rec.calls[-1] == ("delete", "db")


def test_secrets_delete_error(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    class Secrets:
        def delete(self, name: str) -> None:
            raise HomeCloudError("Secret not found", status_code=404)

    class Client:
        secrets = Secrets()

    _patch_client(monkeypatch, Client())
    r = runner.invoke(app, ["secrets", "delete", "nope", "--yes"])
    assert r.exit_code == 1


def test_diagrams_delete_and_shares(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    rec = _Recorder()

    class Diagrams:
        def delete(self, diagram_id: str) -> None:
            rec.rec("delete", diagram_id)

        def list_shares(self, diagram_id: str) -> list[dict[str, Any]]:
            return [{"id": "s1", "label": "demo", "expires_at": None}]

        def create_share(self, diagram_id: str, **kw: Any) -> dict[str, Any]:
            rec.rec("create_share", {"id": diagram_id, **kw})
            return {"id": "s2", "url": "https://x/s"}

        def revoke_share(self, diagram_id: str, share_id: str) -> None:
            rec.rec("revoke", (diagram_id, share_id))

    class Client:
        diagrams = Diagrams()

    _patch_client(monkeypatch, Client())

    assert runner.invoke(app, ["diagrams", "delete", "d1"], input="n\n").exit_code == 1
    assert rec.calls == []
    assert runner.invoke(app, ["diagrams", "delete", "d1", "--yes"]).exit_code == 0
    assert rec.calls[-1] == ("delete", "d1")

    r = runner.invoke(app, ["diagrams", "shares", "list", "d1", "-o", "json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)[0]["id"] == "s1"

    r = runner.invoke(
        app, ["diagrams", "shares", "create", "d1", "--expires-in", "7d", "--label", "team"]
    )
    assert r.exit_code == 0, r.output
    assert rec.calls[-1] == ("create_share", {"id": "d1", "expires_in": "7d", "label": "team"})

    assert (
        runner.invoke(app, ["diagrams", "shares", "create", "d1", "--expires-in", "1y"]).exit_code
        == 1
    )

    r = runner.invoke(app, ["diagrams", "shares", "revoke", "d1", "s2", "-y"])
    assert r.exit_code == 0, r.output
    assert rec.calls[-1] == ("revoke", ("d1", "s2"))


def test_ir_repo_tags_lifecycle(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    rec = _Recorder()

    class Ir:
        def list(self) -> dict[str, Any]:
            return {"items": [{"name": "app", "status": "active", "zot_namespace": "a/app"}]}

        def get(self, name: str) -> dict[str, Any]:
            return {"name": name, "keep_last": 5}

        def delete(self, name: str) -> None:
            rec.rec("delete", name)

        def list_tags(self, name: str) -> dict[str, Any]:
            return {"items": [{"tag": "v1", "digest": "sha256:a", "size_bytes": 1, "image_ref": "r/v1"}]}

        def get_lifecycle(self, name: str) -> dict[str, Any]:
            return {"name": name, "keep_last": 5, "protected_tags": ["prod"]}

        def put_lifecycle(self, name: str, **kw: Any) -> dict[str, Any]:
            rec.rec("put_lifecycle", {"name": name, **kw})
            return {"name": name, **kw}

    class Client:
        ir = Ir()

    _patch_client(monkeypatch, Client())

    r = runner.invoke(app, ["ir", "repo", "list", "-o", "json"])
    assert r.exit_code == 0, r.output

    r = runner.invoke(app, ["ir", "repo", "delete", "app"], input="n\n")
    assert r.exit_code == 1
    assert rec.calls == []
    r = runner.invoke(app, ["ir", "repo", "delete", "app", "--yes"])
    assert r.exit_code == 0, r.output
    assert rec.calls[-1] == ("delete", "app")

    assert runner.invoke(app, ["ir", "repo", "delete"]).exit_code != 0

    r = runner.invoke(app, ["ir", "tags", "list", "app", "-o", "json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)[0]["tag"] == "v1"

    r = runner.invoke(app, ["ir", "lifecycle", "get", "app"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["protected_tags"] == ["prod"]

    r = runner.invoke(
        app,
        ["ir", "lifecycle", "put", "app", "--keep-last", "10", "--protect-tag", "prod", "--protect-tag", "stable"],
    )
    assert r.exit_code == 0, r.output
    assert rec.calls[-1] == (
        "put_lifecycle",
        {"name": "app", "keep_last": 10, "protected_tags": ["prod", "stable"]},
    )

    r = runner.invoke(app, ["ir", "lifecycle", "put", "app", "--clear-protected"])
    assert r.exit_code == 0, r.output
    assert rec.calls[-1][1]["protected_tags"] == []

    assert runner.invoke(app, ["ir", "lifecycle", "put", "app"]).exit_code == 1


def test_fn_get_and_versions(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    class Functions:
        def get(self, name: str) -> dict[str, Any]:
            return {"name": name, "runtime": "python3.12"}

        def list_versions(self, name: str) -> list[dict[str, Any]]:
            return [{"version_number": 2, "id": "v2", "is_latest": True}]

    class Client:
        functions = Functions()

    _patch_client(monkeypatch, Client())

    r = runner.invoke(app, ["fn", "get", "fn1"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["runtime"] == "python3.12"

    r = runner.invoke(app, ["fn", "versions", "list", "fn1", "-o", "json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)[0]["version_number"] == 2


def test_ops_audit_quotas_commands(monkeypatch: pytest.MonkeyPatch, runner: CliRunner) -> None:
    rec = _Recorder()

    class Operations:
        def get(self, op_id: str) -> dict[str, Any]:
            return {"id": op_id, "status": "succeeded", "progress": 100}

    class Audit:
        def list(self, **kw: Any) -> dict[str, Any]:
            rec.rec("audit", kw)
            return {"items": [{"action": "registry.delete", "created_at": "t"}], "total": 1}

    class Quotas:
        def list(self) -> list[dict[str, Any]]:
            return [{"resource_type": "queues", "limit_value": 10, "used_value": 1}]

    class Client:
        operations = Operations()
        audit = Audit()
        quotas = Quotas()

    _patch_client(monkeypatch, Client())

    # Not yet registered on the real app by this module; register on a standalone app.
    test_app = typer.Typer()
    register_ops_commands(test_app)

    r = runner.invoke(test_app, ["operations", "get", "op-1"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["status"] == "succeeded"

    r = runner.invoke(
        test_app,
        ["audit", "list", "--limit", "5", "--action", "registry.delete", "-o", "json"],
    )
    assert r.exit_code == 0, r.output
    assert rec.calls[-1][1] == {
        "limit": 5,
        "offset": 0,
        "action": "registry.delete",
        "resource_type": None,
        "user_id": None,
    }
    assert json.loads(r.stdout)[0]["action"] == "registry.delete"

    assert runner.invoke(test_app, ["audit", "list", "--limit", "501"]).exit_code != 0

    r = runner.invoke(test_app, ["quotas", "list", "-o", "json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)[0]["resource_type"] == "queues"
