"""``homecloud me`` — who am I, what may I do, my devices / MFA / profile.

Auth notes: ``whoami``/``context``/``permissions`` work with a user-bound Access Key (SigV1)
or a console login. ``show`` (without Access Key fallback), ``mfa``, ``devices`` and
``update`` call non-account routes that the API only serves with a console JWT — run
``homecloud login`` for those.
"""

from __future__ import annotations

from typing import Annotated, Any, Optional

import typer
from homecloud_core.errors import HomeCloudError

from homecloud_cli import _mgmt_cmd as m
from homecloud_cli.output import emit

ProfileOpt = Annotated[Optional[str], typer.Option("--profile", help="Profile name")]
OutputOpt = Annotated[str, typer.Option("--output", "-o", help="table|json|yaml|jsonl")]


def flatten_permissions(data: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per (service, action) from an effective-permissions payload."""
    rows: list[dict[str, Any]] = []
    for svc in data.get("services") or []:
        if not isinstance(svc, dict):
            continue
        service = svc.get("service") or svc.get("name") or ""
        actions = svc.get("actions")
        if isinstance(actions, list) and actions:
            for act in actions:
                if isinstance(act, dict):
                    sources = act.get("sources") or []
                    via = ", ".join(
                        str(s.get("policy_name") or s.get("name") or "")
                        for s in sources
                        if isinstance(s, dict)
                    )
                    rows.append(
                        {
                            "service": service,
                            "action": act.get("action", ""),
                            "effect": act.get("effect", ""),
                            "via": via,
                        }
                    )
                else:
                    rows.append({"service": service, "action": str(act), "effect": "", "via": ""})
        else:
            rows.append({"service": service, "action": "", "effect": "", "via": ""})
    return rows


def emit_permissions(data: dict[str, Any], fmt: str) -> None:
    if fmt != "table":
        emit(data, output_format=fmt)
        return
    typer.echo(
        f"user: {data.get('user_id')}  account: {data.get('account_id')}  "
        f"policy documents: {data.get('document_count')}"
    )
    rows = flatten_permissions(data)
    if rows:
        emit(rows, output_format="table", columns=["service", "action", "effect", "via"])
    legacy = data.get("legacy_permissions") or []
    if legacy:
        typer.echo("legacy permissions: " + ", ".join(str(p) for p in legacy))


def register_me_commands(app: typer.Typer) -> None:
    me_app = typer.Typer(
        help="Your identity: whoami, permissions, context, MFA, devices, profile",
        invoke_without_command=True,
        no_args_is_help=False,
    )
    devices_app = typer.Typer(help="Signed-in device sessions (console login required)")
    me_app.add_typer(devices_app, name="devices")
    app.add_typer(me_app, name="me")

    def _show(profile: Optional[str], output: str) -> None:
        try:
            data = m.get_client(profile).identity.me(allow_access_key_fallback=True)
            emit(data, output_format=m.output_format(output))
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)

    @me_app.callback(invoke_without_command=True)
    def me_default(
        ctx: typer.Context,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Show your profile (default when no subcommand is given)."""
        if ctx.invoked_subcommand is not None:
            return
        _show(profile, output)

    @me_app.command("show")
    def me_show(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """Your profile (console login), or an Access Key identity summary without one."""
        _show(profile, output)

    @me_app.command("whoami")
    def me_whoami(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """Resolve the calling principal (Access Key whoami; JWT /auth/me fallback)."""
        try:
            data = m.get_client(profile).identity.whoami()
            emit(data, output_format=m.output_format(output))
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)

    @me_app.command("permissions")
    def me_permissions(
        user: Annotated[
            Optional[str],
            typer.Option("--user", help="User id (another user needs iam.manage)"),
        ] = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Effective Allow/Deny permissions (requires iam.read)."""
        try:
            data = m.get_client(profile).identity.effective_permissions(user)
            emit_permissions(data, m.output_format(output))
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)

    @me_app.command("context")
    def me_context(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """IAM context: account role, groups and the flat permission list."""
        try:
            data = m.get_client(profile).identity.context()
            emit(data, output_format=m.output_format(output))
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)

    @me_app.command("mfa")
    def me_mfa(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """MFA status (console login required)."""
        try:
            data = m.get_client(profile).identity.mfa_status()
            emit(data, output_format=m.output_format(output))
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)

    @me_app.command("update")
    def me_update(
        display_name: Annotated[Optional[str], typer.Option("--display-name")] = None,
        username: Annotated[Optional[str], typer.Option("--username")] = None,
        locale: Annotated[Optional[str], typer.Option("--locale", help="en|he")] = None,
        theme: Annotated[
            Optional[str], typer.Option("--theme", help="homelab|aws|light|midnight")
        ] = None,
        timezone: Annotated[Optional[str], typer.Option("--timezone", help="local|utc")] = None,
        default_region: Annotated[Optional[str], typer.Option("--default-region")] = None,
        task_email: Annotated[
            Optional[bool], typer.Option("--task-email/--no-task-email")
        ] = None,
        security_email: Annotated[
            Optional[bool], typer.Option("--security-email/--no-security-email")
        ] = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Update your own profile (console login required)."""
        fields: dict[str, Any] = {
            "display_name": display_name,
            "username": username,
            "locale": locale,
            "theme": theme,
            "timezone": timezone,
            "default_region": default_region,
        }
        notif = {
            k: v
            for k, v in (("task_email", task_email), ("security_email", security_email))
            if v is not None
        }
        if notif:
            fields["notification_preferences"] = notif
        if all(v is None for v in fields.values()):
            raise typer.BadParameter(
                "Nothing to update: pass --display-name, --username, --locale, --theme, "
                "--timezone, --default-region, --task-email/--security-email"
            )
        try:
            data = m.get_client(profile).identity.update_me(**fields)
            emit(data, output_format=m.output_format(output))
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)

    @devices_app.command("list")
    def devices_list(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """List signed-in devices (console login required)."""
        try:
            rows = m.get_client(profile).identity.devices()
            m.emit_list(
                rows,
                fmt=m.output_format(output),
                preferred=[
                    "id",
                    "label",
                    "device_kind",
                    "ip_address",
                    "location_label",
                    "last_seen_at",
                    "is_current",
                ],
            )
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)

    @devices_app.command("revoke")
    def devices_revoke(
        device_id: Annotated[Optional[str], typer.Argument(help="Device id")] = None,
        others: Annotated[
            bool, typer.Option("--others", help="Revoke every device except this one")
        ] = False,
        yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not prompt")] = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Sign out a device (or all others with --others)."""
        if bool(device_id) == others:
            raise typer.BadParameter("Pass exactly one of DEVICE_ID or --others")
        m.confirm(
            "Sign out ALL other devices?" if others else f"Revoke device {device_id}?", yes
        )
        try:
            client = m.get_client(profile)
            if others:
                client.identity.revoke_other_devices()
                typer.echo("Revoked all other devices.")
            else:
                client.identity.revoke_device(str(device_id))
                typer.echo(f"Revoked device {device_id}.")
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)
