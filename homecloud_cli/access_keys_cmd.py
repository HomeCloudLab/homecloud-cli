"""``homecloud access-keys`` — list / create / delete / rotate Access Keys.

Create and rotate print the ``secret_access_key`` exactly once (the API never returns it
again). Managing another user's keys (``--user``) needs ``access_keys.manage``.
"""

from __future__ import annotations

from typing import Annotated, Optional

import typer
from homecloud_core.errors import HomeCloudError

from homecloud_cli import _mgmt_cmd as m

ProfileOpt = Annotated[Optional[str], typer.Option("--profile", help="Profile name")]
OutputOpt = Annotated[str, typer.Option("--output", "-o", help="table|json|yaml|jsonl")]
UserOpt = Annotated[
    Optional[str],
    typer.Option("--user", help="User id (default: you). Others need access_keys.manage"),
]


def register_access_keys_commands(app: typer.Typer) -> None:
    keys_app = typer.Typer(help="Access Keys: list, create, delete, rotate", no_args_is_help=True)
    app.add_typer(keys_app, name="access-keys")

    @keys_app.command("list")
    def keys_list(user: UserOpt = None, profile: ProfileOpt = None, output: OutputOpt = "table") -> None:
        """List active Access Keys (yours, or --user's)."""
        try:
            rows = m.get_client(profile).access_keys.list(user)
            m.emit_list(
                rows,
                fmt=m.output_format(output),
                preferred=[
                    "access_key_id",
                    "name",
                    "username",
                    "status",
                    "created_at",
                    "last_used_at",
                    "id",
                ],
            )
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)

    @keys_app.command("create")
    def keys_create(
        name: Annotated[str, typer.Argument(help="Key name / label")],
        user: UserOpt = None,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Create an Access Key. The secret is shown ONCE."""
        try:
            data = m.get_client(profile).access_keys.create(name, user_id=user)
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)
        m.show_secret_once(data, output=m.output_format(output))

    @keys_app.command("delete")
    def keys_delete(
        key: Annotated[str, typer.Argument(help="Access Key id (HCAK…) or row UUID")],
        user: UserOpt = None,
        yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not prompt")] = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Revoke an Access Key (requires access_keys.manage)."""
        m.confirm(f"Revoke Access Key {key}? Anything using it will stop working.", yes)
        try:
            m.get_client(profile).access_keys.delete(key, user_id=user)
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)
        typer.echo(f"Revoked Access Key {key}.")

    @keys_app.command("rotate")
    def keys_rotate(
        user: UserOpt = None,
        name: Annotated[str, typer.Option("--name", help="Name for the new key")] = "default",
        yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not prompt")] = False,
        profile: ProfileOpt = None,
        output: OutputOpt = "table",
    ) -> None:
        """Mint a new key and revoke the user's previous keys. The secret is shown ONCE."""
        m.confirm(
            "Rotate: the user's existing Access Keys will be revoked (including the one this "
            "CLI uses if it is theirs — re-run `homecloud configure` with the new secret). "
            "Continue?",
            yes,
        )
        try:
            data = m.get_client(profile).access_keys.rotate(user, name=name)
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            m.fail(exc)
        m.show_secret_once(data, output=m.output_format(output))
