"""CLI: me / access-keys / iam / users commands (mocked SDK client)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from homecloud_core.errors import NotLoggedInError, PermissionDeniedError
from typer.testing import CliRunner

from homecloud_cli.cli import app

UID = "11111111-1111-1111-1111-111111111111"


class _Rec:
    """Records every call as (name, args, kwargs) and returns canned values."""

    def __init__(self, prefix: str, calls: list, returns: dict[str, Any]) -> None:
        self._prefix = prefix
        self._calls = calls
        self._returns = returns

    def __getattr__(self, name: str):
        def call(*args: Any, **kwargs: Any) -> Any:
            self._calls.append((f"{self._prefix}.{name}", args, kwargs))
            value = self._returns.get(f"{self._prefix}.{name}")
            if isinstance(value, Exception):
                raise value
            return value if value is not None else {}

        return call


class FakeClient:
    def __init__(self, calls: list, returns: dict[str, Any]) -> None:
        self.identity = _Rec("identity", calls, returns)
        self.access_keys = _Rec("access_keys", calls, returns)
        self.iam = _Rec("iam", calls, returns)
        self.users = _UsersRec(calls, returns)


class _UsersRec(_Rec):
    def __init__(self, calls: list, returns: dict[str, Any]) -> None:
        super().__init__("users", calls, returns)
        self.members = _Rec("members", calls, returns)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("HOMECLOUD_CONFIG_DIR", str(tmp_path))
    calls: list = []
    returns: dict[str, Any] = {}
    seen_profiles: list = []

    def _client(profile, *args, **kwargs):
        seen_profiles.append(profile)
        return FakeClient(calls, returns)

    monkeypatch.setattr("homecloud_cli.cli._client", _client)
    return calls, returns, seen_profiles


def _names(calls: list) -> list[str]:
    return [c[0] for c in calls]


def test_help_trees(runner: CliRunner) -> None:
    for argv, needles in (
        (["me", "--help"], ["whoami", "permissions", "context", "mfa", "devices", "update"]),
        (["access-keys", "--help"], ["list", "create", "delete", "rotate"]),
        (
            ["iam", "--help"],
            ["policies", "roles", "groups", "service-accounts", "attachments", "simulate", "permissions"],
        ),
        (["users", "--help"], ["list", "create", "update", "delete", "members"]),
        (["users", "members", "--help"], ["list", "invite", "update", "remove"]),
        (["iam", "roles", "--help"], ["list", "get", "create", "delete", "attach", "detach"]),
        (
            ["iam", "groups", "--help"],
            ["list", "get", "create", "delete", "add-member", "remove-member"],
        ),
        (["me", "devices", "--help"], ["list", "revoke"]),
    ):
        result = runner.invoke(app, argv)
        assert result.exit_code == 0, (argv, result.output)
        for needle in needles:
            assert needle in result.output, (argv, needle)


def test_me_default_shows_profile_with_access_key_fallback(runner: CliRunner, fake) -> None:
    calls, returns, _ = fake
    returns["identity.me"] = {"id": UID, "username": "root"}
    result = runner.invoke(app, ["me", "--output", "json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["username"] == "root"
    assert calls[0] == ("identity.me", (), {"allow_access_key_fallback": True})


def test_me_whoami_permissions_context_mfa(runner: CliRunner, fake) -> None:
    calls, returns, seen = fake
    returns["identity.whoami"] = {"principal_id": UID}
    returns["identity.effective_permissions"] = {
        "user_id": UID,
        "account_id": "a",
        "document_count": 1,
        "services": [
            {"service": "so", "actions": [{"action": "so:GetObject", "effect": "Allow", "sources": [{"policy_name": "ReadOnly"}]}]}
        ],
        "legacy_permissions": [],
    }
    returns["identity.context"] = {"role": "owner"}
    returns["identity.mfa_status"] = {"mfa_enabled": True}
    assert runner.invoke(app, ["me", "whoami", "-o", "json", "--profile", "p1"]).exit_code == 0
    assert seen[-1] == "p1"
    perms = runner.invoke(app, ["me", "permissions", "--user", UID])
    assert perms.exit_code == 0, perms.output
    assert "so:GetObject" in perms.output and "ReadOnly" in perms.output
    assert ("identity.effective_permissions", (UID,), {}) in calls
    assert runner.invoke(app, ["me", "context", "-o", "json"]).exit_code == 0
    assert runner.invoke(app, ["me", "mfa", "-o", "json"]).exit_code == 0
    assert "identity.mfa_status" in _names(calls)


def test_me_update_and_devices(runner: CliRunner, fake) -> None:
    calls, returns, _ = fake
    returns["identity.devices"] = [{"id": "d1", "label": "Laptop", "is_current": True}]
    r = runner.invoke(app, ["me", "update", "--display-name", "Dave", "--no-task-email"])
    assert r.exit_code == 0, r.output
    assert (
        "identity.update_me",
        (),
        {
            "display_name": "Dave",
            "username": None,
            "locale": None,
            "theme": None,
            "timezone": None,
            "default_region": None,
            "notification_preferences": {"task_email": False},
        },
    ) in calls
    assert runner.invoke(app, ["me", "update"]).exit_code != 0  # nothing to update
    lst = runner.invoke(app, ["me", "devices", "list"])
    assert lst.exit_code == 0 and "Laptop" in lst.output
    assert runner.invoke(app, ["me", "devices", "revoke", "d1"], input="n\n").exit_code == 1
    assert "identity.revoke_device" not in _names(calls)
    assert runner.invoke(app, ["me", "devices", "revoke", "d1", "--yes"]).exit_code == 0
    assert ("identity.revoke_device", ("d1",), {}) in calls
    assert runner.invoke(app, ["me", "devices", "revoke", "--others", "-y"]).exit_code == 0
    assert "identity.revoke_other_devices" in _names(calls)
    assert runner.invoke(app, ["me", "devices", "revoke", "-y"]).exit_code != 0


def test_jwt_required_error_is_clean(runner: CliRunner, fake) -> None:
    calls, returns, _ = fake
    returns["identity.mfa_status"] = NotLoggedInError(
        "GET /auth/mfa/status needs a console login (JWT)"
    )
    result = runner.invoke(app, ["me", "mfa"])
    assert result.exit_code == 1
    assert "console login" in result.output


def test_access_keys_commands(runner: CliRunner, fake) -> None:
    calls, returns, _ = fake
    returns["access_keys.list"] = [{"access_key_id": "HCAK1", "name": "k", "status": "active"}]
    returns["access_keys.create"] = {"access_key_id": "HCAK2", "secret_access_key": "SECRET-ONCE"}
    returns["access_keys.rotate"] = {"access_key_id": "HCAK3", "secret_access_key": "SECRET-2"}
    lst = runner.invoke(app, ["access-keys", "list", "--user", UID])
    assert lst.exit_code == 0 and "HCAK1" in lst.output
    assert ("access_keys.list", (UID,), {}) in calls
    created = runner.invoke(app, ["access-keys", "create", "ci"])
    assert created.exit_code == 0 and "SECRET-ONCE" in created.output
    assert "shown only once" in created.output
    assert ("access_keys.create", ("ci",), {"user_id": None}) in calls
    assert runner.invoke(app, ["access-keys", "delete", "HCAK1"], input="n\n").exit_code == 1
    assert "access_keys.delete" not in _names(calls)
    assert runner.invoke(app, ["access-keys", "delete", "HCAK1", "--yes", "--user", UID]).exit_code == 0
    assert ("access_keys.delete", ("HCAK1",), {"user_id": UID}) in calls
    rot = runner.invoke(app, ["access-keys", "rotate", "--user", UID, "-y", "--name", "n2"])
    assert rot.exit_code == 0 and "SECRET-2" in rot.output
    assert ("access_keys.rotate", (UID,), {"name": "n2"}) in calls


def test_secret_json_output_is_pure_json(runner: CliRunner, fake) -> None:
    calls, returns, _ = fake
    returns["access_keys.create"] = {"access_key_id": "HCAK2", "secret_access_key": "S"}
    result = runner.invoke(app, ["access-keys", "create", "ci", "-o", "json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["secret_access_key"] == "S"


def test_iam_policies_roles_groups(runner: CliRunner, fake, tmp_path: Path) -> None:
    calls, returns, _ = fake
    returns["iam.list_policies"] = [{"name": "P", "policy_type": "custom", "arn": "arn:p"}]
    returns["iam.list_roles"] = [{"name": "R", "policy_arns": ["arn:p", "arn:q"]}]
    returns["iam.list_groups"] = [{"name": "G", "group_type": "custom", "member_count": 2}]
    returns["iam.list_service_accounts"] = [{"name": "fn"}]
    returns["iam.list_attachments"] = [{"policy_arn": "arn:p", "principal_type": "group"}]
    assert "P" in runner.invoke(app, ["iam", "policies", "list"]).output
    assert runner.invoke(app, ["iam", "policies", "get", "P"]).exit_code == 0
    doc = {"Version": "1", "Statement": []}
    assert (
        runner.invoke(
            app,
            ["iam", "policies", "create", "P2", "--document", json.dumps(doc), "--description", "d"],
        ).exit_code
        == 0
    )
    assert ("iam.create_policy", ("P2", doc), {"description": "d"}) in calls
    f = tmp_path / "doc.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    assert runner.invoke(app, ["iam", "policies", "create", "P3", "--document-file", str(f)]).exit_code == 0
    assert ("iam.create_policy", ("P3", doc), {"description": None}) in calls
    bad = runner.invoke(app, ["iam", "policies", "create", "P4", "--document", "{nope"])
    assert bad.exit_code != 0
    assert runner.invoke(app, ["iam", "policies", "delete", "P2"], input="n\n").exit_code == 1
    assert runner.invoke(app, ["iam", "policies", "delete", "P2", "-y"]).exit_code == 0
    assert ("iam.delete_policy", ("P2",), {}) in calls

    roles = runner.invoke(app, ["iam", "roles", "list"])
    assert roles.exit_code == 0 and "arn:p" in roles.output
    assert runner.invoke(app, ["iam", "roles", "get", "R"]).exit_code == 0
    assert (
        runner.invoke(
            app,
            [
                "iam", "roles", "create", "R2", "--trust", json.dumps(doc),
                "--policy-arn", "arn:a,arn:b", "--managed-policy", "FunctionBasicExecution",
            ],
        ).exit_code
        == 0
    )
    assert (
        "iam.create_role",
        ("R2",),
        {
            "description": None,
            "trust_document": doc,
            "policy_arns": ["arn:a", "arn:b"],
            "managed_policy_names": ["FunctionBasicExecution"],
        },
    ) in calls
    assert runner.invoke(app, ["iam", "roles", "attach", "R2", "arn:p"]).exit_code == 0
    assert ("iam.attach_role_policy", ("R2", "arn:p"), {}) in calls
    assert runner.invoke(app, ["iam", "roles", "detach", "R2", "arn:p"], input="n\n").exit_code == 1
    assert runner.invoke(app, ["iam", "roles", "detach", "R2", "arn:p", "-y"]).exit_code == 0
    assert ("iam.detach_role_policy", ("R2", "arn:p"), {}) in calls
    assert runner.invoke(app, ["iam", "roles", "delete", "R2", "-y"]).exit_code == 0

    assert "G" in runner.invoke(app, ["iam", "groups", "list"]).output
    assert runner.invoke(app, ["iam", "groups", "get", "G"]).exit_code == 0
    assert runner.invoke(app, ["iam", "groups", "create", "G2", "--policy-arn", "arn:p"]).exit_code == 0
    assert ("iam.create_group", ("G2",), {"description": None, "policy_arns": ["arn:p"]}) in calls
    assert runner.invoke(app, ["iam", "groups", "add-member", "G2", UID]).exit_code == 0
    assert ("iam.add_group_member", ("G2", UID), {}) in calls
    assert runner.invoke(app, ["iam", "groups", "remove-member", "G2", UID]).exit_code == 1  # no confirm
    assert runner.invoke(app, ["iam", "groups", "remove-member", "G2", UID, "-y"]).exit_code == 0
    assert ("iam.remove_group_member", ("G2", UID), {}) in calls
    assert runner.invoke(app, ["iam", "groups", "delete", "G2", "-y"]).exit_code == 0

    assert "fn" in runner.invoke(app, ["iam", "service-accounts", "list"]).output
    assert runner.invoke(app, ["iam", "service-accounts", "get", "fn"]).exit_code == 0

    lst = runner.invoke(app, ["iam", "attachments", "list", "--type", "group", "--id", UID])
    assert lst.exit_code == 0 and "arn:p" in lst.output
    assert runner.invoke(
        app, ["iam", "attachments", "attach", "arn:p", "--type", "group", "--id", UID]
    ).exit_code == 0
    assert ("iam.attach_policy", ("arn:p", "group", UID), {}) in calls
    assert runner.invoke(
        app, ["iam", "attachments", "detach", "arn:p", "--type", "group", "--id", UID, "-y"]
    ).exit_code == 0
    assert ("iam.detach_policy", ("arn:p", "group", UID), {}) in calls


def test_iam_simulate_and_permissions(runner: CliRunner, fake) -> None:
    calls, returns, _ = fake
    returns["iam.simulate"] = {
        "decision": "Deny",
        "action": "so:GetObject",
        "resource": "*",
        "reasons": [{"effect": "Deny", "kind": "group", "name": "Readers", "policy_name": "X"}],
    }
    returns["iam.effective_permissions"] = {"user_id": UID, "account_id": "a", "services": [], "document_count": 0}
    sim = runner.invoke(app, ["iam", "simulate", "so:GetObject", "--resource", "so:b/*", "--user", UID])
    assert sim.exit_code == 0 and "Deny" in sim.output and "Readers" in sim.output
    assert ("iam.simulate", ("so:GetObject",), {"resource": "so:b/*", "user_id": UID}) in calls
    assert runner.invoke(app, ["iam", "permissions", "--user", UID]).exit_code == 0
    assert ("iam.effective_permissions", (UID,), {}) in calls


def test_users_and_members(runner: CliRunner, fake) -> None:
    calls, returns, _ = fake
    returns["users.list"] = [
        {"username": "bob", "is_active": True, "groups": [{"name": "Builders"}], "id": UID}
    ]
    returns["users.create"] = {"username": "bob", "access_key_id": "HCAKX", "secret_access_key": "SEC"}
    returns["members.list"] = [{"username": "eve", "role": "viewer", "status": "active"}]
    lst = runner.invoke(app, ["users", "list"])
    assert lst.exit_code == 0 and "bob" in lst.output and "Builders" in lst.output
    cr = runner.invoke(
        app,
        [
            "users", "create", "carol", "--password", "pw12345678", "--email", "c@x.io",
            "--group-id", "g1", "--access-template", "reader", "--create-access-key",
        ],
    )
    assert cr.exit_code == 0 and "SEC" in cr.output
    assert (
        "users.create",
        ("carol", "pw12345678"),
        {
            "email": "c@x.io",
            "group_ids": ["g1"],
            "policy_arns": [],
            "access_template": "reader",
            "system_group": None,
            "account_role": None,
            "create_access_key": True,
        },
    ) in calls
    prompted = runner.invoke(app, ["users", "create", "dan"], input="pw12345678\npw12345678\n")
    assert prompted.exit_code == 0, prompted.output
    assert calls[-1][1] == ("dan", "pw12345678")
    assert runner.invoke(app, ["users", "update", UID, "--inactive"]).exit_code == 0
    assert (
        "users.update",
        (UID,),
        {"is_active": False, "access_template": None, "system_group": None, "account_role": None},
    ) in calls
    assert runner.invoke(app, ["users", "update", UID]).exit_code != 0
    assert runner.invoke(app, ["users", "delete", UID], input="n\n").exit_code == 1
    assert "users.delete" not in _names(calls)
    assert runner.invoke(app, ["users", "delete", UID, "-y"]).exit_code == 0
    assert ("users.delete", (UID,), {}) in calls

    assert "eve" in runner.invoke(app, ["users", "members", "list"]).output
    inv = runner.invoke(
        app, ["users", "members", "invite", "x@y.io", "--role", "developer", "--policy-arn", "arn:p"]
    )
    assert inv.exit_code == 0, inv.output
    assert (
        "members.invite",
        ("x@y.io",),
        {
            "role": "developer",
            "access_template": None,
            "system_group": None,
            "group_ids": [],
            "policy_arns": ["arn:p"],
        },
    ) in calls
    assert runner.invoke(app, ["users", "members", "update", UID, "--access-template", "admin"]).exit_code == 0
    assert runner.invoke(app, ["users", "members", "update", UID]).exit_code != 0
    assert runner.invoke(app, ["users", "members", "remove", UID], input="n\n").exit_code == 1
    assert runner.invoke(app, ["users", "members", "remove", UID, "-y"]).exit_code == 0
    assert ("members.remove", (UID,), {}) in calls


def test_403_prints_missing_permission(runner: CliRunner, fake) -> None:
    calls, returns, _ = fake
    returns["iam.create_group"] = PermissionDeniedError(
        "Permission denied: iam.manage", status_code=403, detail="Permission denied: iam.manage"
    )
    result = runner.invoke(app, ["iam", "groups", "create", "g"])
    assert result.exit_code == 1
    assert "missing permission 'iam.manage'" in result.output
    assert "homecloud me permissions" in result.output


def test_403_without_permission_name_still_clear(runner: CliRunner, fake) -> None:
    calls, returns, _ = fake
    returns["users.list"] = PermissionDeniedError(
        "ServiceAccount Access Keys cannot use this management route", status_code=403, detail={"code": "x"}
    )
    result = runner.invoke(app, ["users", "list"])
    assert result.exit_code == 1
    assert "cannot use this management route" in result.output
