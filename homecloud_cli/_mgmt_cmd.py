"""Shared helpers for the identity/IAM command modules (me, access-keys, iam, users).

Kept separate from ``cli.py`` so these commands do not depend on (or conflict with)
edits to the big CLI module. ``_client`` / ``_handle_error`` are looked up lazily on
``homecloud_cli.cli`` so tests can monkeypatch ``homecloud_cli.cli._client``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

import typer
from homecloud_core.errors import HomeCloudError

from homecloud_cli.output import emit

_PERMISSION_RE = re.compile(r"Permission denied:\s*([A-Za-z0-9_.:*\-/]+)")


def get_client(profile: Optional[str]):
    from homecloud_cli.cli import _client

    return _client(profile)


def output_format(value: str) -> str:
    from homecloud_cli.cli import _output_option

    return _output_option(value)


def missing_permission(exc: BaseException) -> str | None:
    """Return the IAM permission named in a 403 ``Permission denied: <perm>`` error."""
    if not isinstance(exc, HomeCloudError) or exc.status_code != 403:
        return None
    for source in (exc.detail, str(exc)):
        text = source if isinstance(source, str) else json.dumps(source, default=str)
        match = _PERMISSION_RE.search(text or "")
        if match:
            return match.group(1)
    return None


def permission_denied_message(exc: BaseException) -> str | None:
    """Clear 'missing permission X' text for 403s (None if not a 403)."""
    if not isinstance(exc, HomeCloudError) or exc.status_code != 403:
        return None
    perm = missing_permission(exc)
    if perm:
        return (
            f"Permission denied: your identity is missing permission '{perm}'.\n"
            "Ask an account admin to grant it (attach a policy allowing it), or retry with "
            "a profile that has it. Check yours: homecloud me permissions"
        )
    base = str(exc).strip() or "Permission denied"
    return f"{base}\nCheck your access with: homecloud me permissions"


def fail(exc: BaseException) -> None:
    """Print a managed error (403 gets a 'missing permission' explanation) and exit 1."""
    from homecloud_cli.cli import _handle_error, _print_error

    message = permission_denied_message(exc)
    if message is not None:
        _print_error(message)
        raise typer.Exit(code=1)
    _handle_error(exc)


def confirm(prompt: str, yes: bool) -> None:
    """Destructive-action guard: ``--yes`` or interactive confirmation, else exit 1."""
    if yes:
        return
    if not typer.confirm(prompt, default=False):
        typer.echo("Cancelled.")
        raise typer.Exit(code=1)


def load_json(inline: Optional[str], file: Optional[Path], *, what: str) -> Any:
    """Parse JSON from ``--<what>`` text or ``--<what>-file`` (file wins if both)."""
    if file is not None:
        raw = file.read_text(encoding="utf-8-sig")
    elif inline is not None:
        raw = inline
    else:
        raise typer.BadParameter(f"{what} JSON required (inline or --{what}-file)")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"Invalid JSON for {what}: {exc.msg}") from exc


def show_secret_once(data: dict[str, Any], *, output: str) -> None:
    """Emit a create/rotate response; remind that the secret is shown only once."""
    emit(data, output_format=output)
    if output == "table" and data.get("secret_access_key"):
        typer.secho(
            "Save the secret_access_key now — it is shown only once and cannot be retrieved later.",
            fg=typer.colors.YELLOW,
            err=True,
        )


def pick_columns(rows: list[dict[str, Any]], preferred: list[str]) -> list[str]:
    """Preferred columns that exist in at least one row (falls back to all keys)."""
    present = [c for c in preferred if any(c in row for row in rows)]
    if present:
        return present
    keys: list[str] = []
    for row in rows:
        for key in row:
            if key not in keys:
                keys.append(key)
    return keys


def emit_list(rows: list[dict[str, Any]], *, fmt: str, preferred: list[str]) -> None:
    emit(rows, output_format=fmt, columns=pick_columns(rows, preferred))


def split_csv(values: Optional[list[str]]) -> list[str]:
    """Flatten repeated ``--opt a,b --opt c`` into ``[a, b, c]``."""
    out: list[str] = []
    for value in values or []:
        out.extend(part.strip() for part in value.split(",") if part.strip())
    return out
