"""``homecloud iam`` — policies, roles, groups, service accounts, attachments, simulate.

Thin CLI over ``/accounts/{id}/iam/*``. Auth: user-bound Access Key (SigV1) or console
login. IAM is enforced server-side: reads need ``iam.read``, writes ``iam.manage``;
a 403 prints which permission is missing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from homecloud_core.errors import HomeCloudError

from homecloud_cli import _mgmt_cmd as m
from homecloud_cli.me_cmd import emit_permissions
from homecloud_cli.output import emit

ProfileOpt = Annotated[Optional[str], typer.Option("--profile", help="Profile name")]
OutputOpt = Annotated[str, typer.Option("--output", "-o", help="table|json|yaml|jsonl")]
YesOpt = Annotated[bool, typer.Option("--yes", "-y", help="Do not prompt for confirmation")]
PRINCIPAL_HELP = "Principal type: user|role|service_account|group"

_ERRORS = (HomeCloudError, FileNotFoundError, ValueError)


def _stringify_list_cells(rows: list[dict[str, Any]], *keys: str) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        copy = dict(row)
        for key in keys:
            value = copy.get(key)
            if isinstance(value, list):
                copy[key] = ", ".join(str(v) for v in value)
        out.append(copy)
    return out


def register_iam_commands(app: typer.Typer) -> None:
    iam_app = typer.Typer(
        help="IAM: policies, roles, groups, service accounts, attachments, simulate",
        no_args_is_help=True,
    )
    policies_app = typer.Typer(help="Managed and custom policies", no_args_is_help=True)
    roles_app = typer.Typer(help="Roles (trust + attached policies)", no_args_is_help=True)
    groups_app = typer.Typer(help="Groups and membership", no_args_is_help=True)
    sa_app = typer.Typer(help="Service accounts (read-only)", no_args_is_help=True)
    att_app = typer.Typer(help="Policy attachments on principals", no_args_is_help=True)
    iam_app.add_typer(policies_app, name="policies")
    iam_app.add_typer(roles_app, name="roles")
    iam_app.add_typer(groups_app, name="groups")
    iam_app.add_typer(sa_app, name="service-accounts")
    iam_app.add_typer(att_app, name="attachments")
    app.add_typer(iam_app, name="iam")

    def client(profile: Optional[str]):
        return m.get_client(profile).iam

    # -- policies ----------------------------------------------------------------

    @policies_app.command("list")
    def policies_list(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """List policies (requires iam.read)."""
        try:
            rows = client(profile).list_policies()
            m.emit_list(
                rows,
                fmt=m.output_format(output),
                preferred=["name", "policy_type", "default_version", "arn", "description"],
            )
        except _ERRORS as exc:
            m.fail(exc)

    @policies_app.command("get")
    def policies_get(
        policy: Annotated[str, typer.Argument(help="Policy id or name")],
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Show a policy with its default-version document (requires iam.read)."""
        try:
            emit(client(profile).get_policy(policy), output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @policies_app.command("create")
    def policies_create(
        name: Annotated[str, typer.Argument(help="Policy name")],
        document: Annotated[
            Optional[str], typer.Option("--document", help="Policy JSON (inline)")
        ] = None,
        document_file: Annotated[
            Optional[Path], typer.Option("--document-file", exists=True, readable=True)
        ] = None,
        description: Annotated[Optional[str], typer.Option("--description")] = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Create a custom policy (requires iam.manage)."""
        doc = m.load_json(document, document_file, what="document")
        try:
            data = client(profile).create_policy(name, doc, description=description)
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @policies_app.command("new-version")
    def policies_new_version(
        policy: Annotated[str, typer.Argument(help="Policy id or name")],
        document: Annotated[Optional[str], typer.Option("--document")] = None,
        document_file: Annotated[
            Optional[Path], typer.Option("--document-file", exists=True, readable=True)
        ] = None,
        no_default: Annotated[
            bool, typer.Option("--no-default", help="Do not make this version the default")
        ] = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Add a policy version (requires iam.manage)."""
        doc = m.load_json(document, document_file, what="document")
        try:
            data = client(profile).create_policy_version(policy, doc, set_as_default=not no_default)
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @policies_app.command("delete")
    def policies_delete(
        policy: Annotated[str, typer.Argument(help="Policy id or name")],
        yes: YesOpt = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Delete a custom policy (requires iam.manage)."""
        m.confirm(f"Delete policy {policy}?", yes)
        try:
            client(profile).delete_policy(policy)
        except _ERRORS as exc:
            m.fail(exc)
        typer.echo(f"Deleted policy {policy}.")

    # -- roles -------------------------------------------------------------------

    @roles_app.command("list")
    def roles_list(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """List roles (requires iam.read)."""
        try:
            rows = client(profile).list_roles()
            fmt = m.output_format(output)
            if fmt == "table":
                rows = _stringify_list_cells(rows, "policy_arns")
            m.emit_list(
                rows,
                fmt=fmt,
                preferred=["name", "arn", "role_version", "description", "policy_arns"],
            )
        except _ERRORS as exc:
            m.fail(exc)

    @roles_app.command("get")
    def roles_get(
        role: Annotated[str, typer.Argument(help="Role id or name")],
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Show a role with trust document and attached policies (requires iam.read)."""
        try:
            emit(client(profile).get_role(role), output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @roles_app.command("create")
    def roles_create(
        name: Annotated[str, typer.Argument(help="Role name")],
        description: Annotated[Optional[str], typer.Option("--description")] = None,
        trust: Annotated[
            Optional[str], typer.Option("--trust", help="Trust document JSON (inline)")
        ] = None,
        trust_file: Annotated[
            Optional[Path], typer.Option("--trust-file", exists=True, readable=True)
        ] = None,
        policy_arn: Annotated[
            Optional[list[str]], typer.Option("--policy-arn", help="Repeatable / comma-separated")
        ] = None,
        managed_policy: Annotated[
            Optional[list[str]],
            typer.Option("--managed-policy", help="Managed policy name (repeatable)"),
        ] = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Create a role (requires iam.manage)."""
        trust_doc = m.load_json(trust, trust_file, what="trust") if (trust or trust_file) else None
        try:
            data = client(profile).create_role(
                name,
                description=description,
                trust_document=trust_doc,
                policy_arns=m.split_csv(policy_arn),
                managed_policy_names=m.split_csv(managed_policy),
            )
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @roles_app.command("delete")
    def roles_delete(
        role: Annotated[str, typer.Argument(help="Role id or name")],
        yes: YesOpt = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Delete a role (requires iam.manage)."""
        m.confirm(f"Delete role {role}?", yes)
        try:
            client(profile).delete_role(role)
        except _ERRORS as exc:
            m.fail(exc)
        typer.echo(f"Deleted role {role}.")

    @roles_app.command("attach")
    def roles_attach(
        role: Annotated[str, typer.Argument(help="Role id or name")],
        policy_arn: Annotated[str, typer.Argument(help="Policy ARN")],
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Attach a policy to a role (requires iam.manage)."""
        try:
            data = client(profile).attach_role_policy(role, policy_arn)
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @roles_app.command("detach")
    def roles_detach(
        role: Annotated[str, typer.Argument(help="Role id or name")],
        policy_arn: Annotated[str, typer.Argument(help="Policy ARN")],
        yes: YesOpt = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Detach a policy from a role (requires iam.manage)."""
        m.confirm(f"Detach {policy_arn} from role {role}?", yes)
        try:
            client(profile).detach_role_policy(role, policy_arn)
        except _ERRORS as exc:
            m.fail(exc)
        typer.echo(f"Detached {policy_arn} from role {role}.")

    @roles_app.command("trust")
    def roles_trust(
        role: Annotated[str, typer.Argument(help="Role id or name")],
        trust: Annotated[Optional[str], typer.Option("--trust")] = None,
        trust_file: Annotated[
            Optional[Path], typer.Option("--trust-file", exists=True, readable=True)
        ] = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Replace a role's trust document (requires iam.manage)."""
        doc = m.load_json(trust, trust_file, what="trust")
        try:
            data = client(profile).update_role_trust(role, doc)
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    # -- groups ------------------------------------------------------------------

    @groups_app.command("list")
    def groups_list(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """List groups (requires iam.read)."""
        try:
            rows = client(profile).list_groups()
            m.emit_list(
                rows,
                fmt=m.output_format(output),
                preferred=["name", "group_type", "member_count", "arn", "description"],
            )
        except _ERRORS as exc:
            m.fail(exc)

    @groups_app.command("get")
    def groups_get(
        group: Annotated[str, typer.Argument(help="Group id or name")],
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Show a group and its members (requires iam.read)."""
        try:
            emit(client(profile).get_group(group), output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @groups_app.command("create")
    def groups_create(
        name: Annotated[str, typer.Argument(help="Group name")],
        description: Annotated[Optional[str], typer.Option("--description")] = None,
        policy_arn: Annotated[
            Optional[list[str]], typer.Option("--policy-arn", help="Repeatable / comma-separated")
        ] = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Create a custom group (requires iam.manage)."""
        try:
            data = client(profile).create_group(
                name, description=description, policy_arns=m.split_csv(policy_arn)
            )
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @groups_app.command("delete")
    def groups_delete(
        group: Annotated[str, typer.Argument(help="Group id or name")],
        yes: YesOpt = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Delete a custom group (requires iam.manage)."""
        m.confirm(f"Delete group {group}?", yes)
        try:
            client(profile).delete_group(group)
        except _ERRORS as exc:
            m.fail(exc)
        typer.echo(f"Deleted group {group}.")

    @groups_app.command("add-member")
    def groups_add_member(
        group: Annotated[str, typer.Argument(help="Group id or name")],
        user_id: Annotated[str, typer.Argument(help="User id")],
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Add a user to a group (requires iam.manage)."""
        try:
            data = client(profile).add_group_member(group, user_id)
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @groups_app.command("remove-member")
    def groups_remove_member(
        group: Annotated[str, typer.Argument(help="Group id or name")],
        user_id: Annotated[str, typer.Argument(help="User id")],
        yes: YesOpt = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Remove a user from a group (requires iam.manage)."""
        m.confirm(f"Remove user {user_id} from group {group}?", yes)
        try:
            client(profile).remove_group_member(group, user_id)
        except _ERRORS as exc:
            m.fail(exc)
        typer.echo(f"Removed {user_id} from group {group}.")

    # -- service accounts ----------------------------------------------------------

    @sa_app.command("list")
    def sa_list(profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """List service accounts (requires iam.read)."""
        try:
            rows = client(profile).list_service_accounts()
            m.emit_list(
                rows,
                fmt=m.output_format(output),
                preferred=["name", "arn", "description", "id"],
            )
        except _ERRORS as exc:
            m.fail(exc)

    @sa_app.command("get")
    def sa_get(
        service_account: Annotated[str, typer.Argument(help="Service account id or name")],
        profile: ProfileOpt = None,
        output: OutputOpt = "json",
    ) -> None:
        """Show a service account (requires iam.read)."""
        try:
            data = client(profile).get_service_account(service_account)
            emit(data, output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    # -- attachments ---------------------------------------------------------------

    @att_app.command("list")
    def att_list(
        principal_type: Annotated[str, typer.Option("--type", help=PRINCIPAL_HELP)],
        principal_id: Annotated[str, typer.Option("--id", help="Principal id")],
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """List policies attached to a principal (requires iam.read)."""
        try:
            rows = client(profile).list_attachments(principal_type, principal_id)
            m.emit_list(
                rows,
                fmt=m.output_format(output),
                preferred=["policy_arn", "principal_type", "principal_id", "created_at"],
            )
        except _ERRORS as exc:
            m.fail(exc)

    @att_app.command("attach")
    def att_attach(
        policy_arn: Annotated[str, typer.Argument(help="Policy ARN")],
        principal_type: Annotated[str, typer.Option("--type", help=PRINCIPAL_HELP)],
        principal_id: Annotated[str, typer.Option("--id", help="Principal id")],
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Attach a policy to a user/role/group/service account (requires iam.manage)."""
        try:
            client(profile).attach_policy(policy_arn, principal_type, principal_id)
        except _ERRORS as exc:
            m.fail(exc)
        typer.echo(f"Attached {policy_arn} to {principal_type} {principal_id}.")

    @att_app.command("detach")
    def att_detach(
        policy_arn: Annotated[str, typer.Argument(help="Policy ARN")],
        principal_type: Annotated[str, typer.Option("--type", help=PRINCIPAL_HELP)],
        principal_id: Annotated[str, typer.Option("--id", help="Principal id")],
        yes: YesOpt = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Detach a policy from a principal (requires iam.manage)."""
        m.confirm(f"Detach {policy_arn} from {principal_type} {principal_id}?", yes)
        try:
            client(profile).detach_policy(policy_arn, principal_type, principal_id)
        except _ERRORS as exc:
            m.fail(exc)
        typer.echo(f"Detached {policy_arn} from {principal_type} {principal_id}.")

    # -- evaluation / registry -------------------------------------------------------

    @iam_app.command("simulate")
    def iam_simulate(
        action: Annotated[str, typer.Argument(help="Action, e.g. so:GetObject")],
        resource: Annotated[str, typer.Option("--resource", help="Resource ARN/pattern")] = "*",
        user: Annotated[
            Optional[str], typer.Option("--user", help="User id (others need iam.manage)")
        ] = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Dry-run: would this principal be allowed? (requires iam.read)."""
        try:
            data = client(profile).simulate(action, resource=resource, user_id=user)
        except _ERRORS as exc:
            m.fail(exc)
        fmt = m.output_format(output)
        if fmt == "table":
            typer.echo(f"{data.get('decision')}  {data.get('action')}  on  {data.get('resource')}")
            reasons = data.get("reasons") or []
            if reasons:
                emit(
                    reasons,
                    output_format="table",
                    columns=m.pick_columns(reasons, ["effect", "kind", "name", "policy_name", "sid"]),
                )
        else:
            emit(data, output_format=fmt)

    @iam_app.command("permissions")
    def iam_permissions(
        user: Annotated[
            Optional[str], typer.Option("--user", help="User id (others need iam.manage)")
        ] = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Effective permissions (same as `homecloud me permissions`)."""
        try:
            data = client(profile).effective_permissions(user)
            emit_permissions(data, m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)

    @iam_app.command("registry")
    def iam_registry(profile: ProfileOpt = None, output: OutputOpt = "json") -> None:
        """Known IAM actions, conditions and managed policies (requires iam.read)."""
        try:
            emit(client(profile).registry(), output_format=m.output_format(output))
        except _ERRORS as exc:
            m.fail(exc)
