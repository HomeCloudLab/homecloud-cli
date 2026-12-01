"""``homecloud users`` — account IAM users and members (invitations).

Auth: user-bound Access Key (SigV1) or console login. Everything needs
``members.manage`` (invite: ``members.invite``) — enforced server-side; a 403 prints which
permission is missing.
"""

from __future__ import annotations

from typing import Annotated, Optional

import typer
from homecloud_core.errors import HomeCloudError

from homecloud_cli import _mgmt_cmd as m
from homecloud_cli.output import emit

ProfileOpt = Annotated[Optional[str], typer.Option("--profile", help="Profile name")]
OutputOpt = Annotated[str, typer.Option("--output", "-o", help="table|json|yaml|jsonl")]
YesOpt = Annotated[bool, typer.Option("--yes", "-y", help="Do not prompt for confirmation")]
TemplateOpt = Annotated[
    Optional[str],
    typer.Option("--access-template", help="owner|admin|builder|reader (system group shortcut)"),
]
SystemGroupOpt = Annotated[
    Optional[str],
    typer.Option("--system-group", help="AccountOwners|AccountAdmins|Builders|Readers"),
]
RoleOpt = Annotated[
    Optional[str], typer.Option("--role", help="Deprecated alias: owner|admin|developer|viewer")
]
GroupIdsOpt = Annotated[
    Optional[list[str]], typer.Option("--group-id", help="IAM group id (repeatable)")
]
PolicyArnsOpt = Annotated[
    Optional[list[str]], typer.Option("--policy-arn", help="Policy ARN (repeatable)")
]

_ERRORS = (HomeCloudError, FileNotFoundError, ValueError)


def _user_rows_for_table(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        copy = dict(row)
        copy["groups"] = ", ".join(
            str(g.get("name", g)) if isinstance(g, dict) else str(g)
            for g in row.get("groups") or []
        )
        out.append(copy)
    return out


def register_users_commands(app: typer.Typer) -> None:
    users_app = typer.Typer(help="Account IAM users and members", no_args_is_help=True)
    members_app = typer.Typer(help="Invitations and members", no_args_is_help=True)
    users_app.add_typer(members_app, name="members")
    app.add_typer(users_app, name="users")

    def users(profile: Optional[str]):
        return m.get_client(profile).users

    @users_app.command("list")
    def users_list(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """List account users (requires members.manage)."""
        try:
            rows = users(profile).list()
            fmt = m.output_format(output)
            if fmt == "table":
                rows = _user_rows_for_table(rows)
            m.emit_list(
                rows,
                fmt=fmt,
                preferred=[
                    "username",
                    "email",
                    "is_active",
                    "is_root",
                    "mfa_enabled",
                    "groups",
                    "id",
                ],
            )
        except _ERRORS as exc:
            m.fail(exc)

    @users_app.command("create")
    def users_create(
        username: Annotated[str, typer.Argument(help="Username (3-100 chars)")],
        password: Annotated[
            Optional[str],
            typer.Option("--password", help="Initial password (prompted if omitted)"),
        ] = None,
        email: Annotated[Optional[str], typer.Option("--email")] = None,
        group_id: GroupIdsOpt = None,
        policy_arn: PolicyArnsOpt = None,
        access_template: TemplateOpt = None,
        system_group: SystemGroupOpt = None,
        role: RoleOpt = None,
        create_access_key: Annotated[
            bool,
            typer.Option("--create-access-key", help="Also mint an Access Key (secret shown once)"),
        ] = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Create a user with an initial password (requires members.manage)."""
        if password is None:
            password = typer.prompt("Initial password", hide_input=True, confirmation_prompt=True)
        try:
            data = users(profile).create(
                username,
                password,
                email=email,
                group_ids=m.split_csv(group_id),
                policy_arns=m.split_csv(policy_arn),
                access_template=access_template,
                system_group=system_group,
                account_role=role,
                create_access_key=create_access_key,
            )
        except _ERRORS as exc:
            m.fail(exc)
        m.show_secret_once(data, output=m.output_format(output))

    @users_app.command("update")
    def users_update(
        user_id: Annotated[str, typer.Argument(help="User id")],
        active: Annotated[
            Optional[bool], typer.Option("--active/--inactive", help="Enable or disable the user")
        ] = None,
        access_template: TemplateOpt = None,
        system_group: SystemGroupOpt = None,
        role: RoleOpt = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Enable/disable a user or change their access template (requires members.manage)."""
        if active is None and not (access_template or system_group or role):
            raise typer.BadParameter(
                "Nothing to update: pass --active/--inactive, --access-template, "
                "--system-group or --role"
            )
        try:
            data = users(profile).update(
                user_id,
                is_active=active,
                access_template=access_template,
                system_group=system_group,
                account_role=role,
            )
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @users_app.command("delete")
    def users_delete(
        user_id: Annotated[str, typer.Argument(help="User id")],
        yes: YesOpt = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Delete a user and revoke their Access Keys (requires members.manage)."""
        m.confirm(f"Delete user {user_id}? Their Access Keys are revoked.", yes)
        try:
            users(profile).delete(user_id)
        except _ERRORS as exc:
            m.fail(exc)
        typer.echo(f"Deleted user {user_id}.")

    # -- members -----------------------------------------------------------------

    @members_app.command("list")
    def members_list(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """List members (requires members.manage)."""
        try:
            rows = users(profile).members.list()
            m.emit_list(
                rows,
                fmt=m.output_format(output),
                preferred=["username", "email", "role", "status", "id", "user_id"],
            )
        except _ERRORS as exc:
            m.fail(exc)

    @members_app.command("invite")
    def members_invite(
        email: Annotated[str, typer.Argument(help="Email address to invite")],
        group_id: GroupIdsOpt = None,
        policy_arn: PolicyArnsOpt = None,
        access_template: TemplateOpt = None,
        system_group: SystemGroupOpt = None,
        role: RoleOpt = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Invite a member by email (requires members.invite)."""
        try:
            data = users(profile).members.invite(
                email,
                role=role,
                access_template=access_template,
                system_group=system_group,
                group_ids=m.split_csv(group_id),
                policy_arns=m.split_csv(policy_arn),
            )
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @members_app.command("update")
    def members_update(
        member_id: Annotated[str, typer.Argument(help="Member (user) id")],
        access_template: TemplateOpt = None,
        system_group: SystemGroupOpt = None,
        role: RoleOpt = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Change a member's access template (requires members.manage)."""
        if not (access_template or system_group or role):
            raise typer.BadParameter(
                "One of --access-template, --system-group or --role is required"
            )
        try:
            data = users(profile).members.update(
                member_id,
                role=role,
                access_template=access_template,
                system_group=system_group,
            )
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @members_app.command("remove")
    def members_remove(
        member_id: Annotated[str, typer.Argument(help="Member (user) id")],
        yes: YesOpt = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Remove a member (requires members.manage)."""
        m.confirm(f"Remove member {member_id}?", yes)
        try:
            users(profile).members.remove(member_id)
        except _ERRORS as exc:
            m.fail(exc)
        typer.echo(f"Removed member {member_id}.")
