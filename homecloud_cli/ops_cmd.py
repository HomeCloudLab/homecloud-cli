"""Operations / audit / quotas CLI — read-only platform commands.

Register from ``cli.py``::

    from homecloud_cli.ops_cmd import register_ops_commands
    register_ops_commands(app)
"""

from __future__ import annotations

from typing import Annotated, Optional

import typer
from homecloud_core.errors import HomeCloudError

from homecloud_cli.output import emit


def _opt(value: str) -> str:
    from homecloud_cli.cli import _output_option as _o

    return _o(value)


def _client(profile: Optional[str]):
    from homecloud_cli.cli import _client as _c

    return _c(profile)


def _handle_error(exc: BaseException) -> None:
    from homecloud_cli.cli import _handle_error as _h

    _h(exc)


def register_ops_commands(app: typer.Typer) -> None:
    """Attach ``operations``, ``audit`` and ``quotas`` sub-apps to the root app."""
    operations_app = typer.Typer(help="Platform operations (long-running resource actions)")
    audit_app = typer.Typer(help="Account audit log")
    quotas_app = typer.Typer(help="Account quota limits and usage")

    @operations_app.command("get")
    def operations_get(
        operation_id: Annotated[str, typer.Argument(help="Operation id (UUID)")],
        profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
        output: Annotated[str, typer.Option("--output", "-o", help="json|table|yaml")] = "json",
    ) -> None:
        """Show an operation: status, progress, error (requires resources.read)."""
        try:
            result = _client(profile).operations.get(operation_id)
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            _handle_error(exc)
        emit(result, output_format=_opt(output))

    @audit_app.command("list")
    def audit_list(
        limit: Annotated[
            int, typer.Option("--limit", "-n", min=1, max=500, help="Max entries (1-500)")
        ] = 100,
        offset: Annotated[int, typer.Option("--offset", min=0, help="Skip this many entries")] = 0,
        action: Annotated[
            Optional[str], typer.Option("--action", help="Filter by action, e.g. registry.delete")
        ] = None,
        resource_type: Annotated[
            Optional[str], typer.Option("--resource-type", help="Filter by resource type")
        ] = None,
        user_id: Annotated[
            Optional[str], typer.Option("--user-id", help="Filter by user id (UUID)")
        ] = None,
        profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
        output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml|jsonl")] = "table",
    ) -> None:
        """List audit log entries (requires audit.read)."""
        try:
            data = _client(profile).audit.list(
                limit=limit,
                offset=offset,
                action=action,
                resource_type=resource_type,
                user_id=user_id,
            )
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            _handle_error(exc)
        items = data.get("items", []) if isinstance(data, dict) else data
        emit(
            items,
            output_format=_opt(output),
            columns=["created_at", "action", "resource_type", "resource_id", "user_id"],
        )

    @quotas_app.command("list")
    def quotas_list(
        profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
        output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
    ) -> None:
        """List quota limits and current usage."""
        try:
            items = _client(profile).quotas.list()
        except (HomeCloudError, FileNotFoundError, ValueError) as exc:
            _handle_error(exc)
        emit(
            items,
            output_format=_opt(output),
            columns=["resource_type", "used_value", "limit_value", "updated_at"],
        )

    app.add_typer(operations_app, name="operations")
    app.add_typer(audit_app, name="audit")
    app.add_typer(quotas_app, name="quotas")
