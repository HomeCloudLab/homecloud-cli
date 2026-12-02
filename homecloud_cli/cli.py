"""Typer CLI — thin wrapper over homecloud_sdk."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Optional

import typer
from homecloud_core.defaults import DEFAULT_PROFILE
from homecloud_core.errors import HomeCloudError

from homecloud_cli import __version__
from homecloud_cli.output import emit

if TYPE_CHECKING:
    from homecloud_sdk import HomeCloudClient

# Keep in sync with homecloud_sdk.so_parallel.DEFAULT_SO_WORKERS (avoid importing SDK at startup).
_SO_DEFAULT_WORKERS = 10


def _rich_console(**kwargs: Any):
    from rich.console import Console

    return Console(**kwargs)

# Managed errors are printed by ``main()`` / ``_handle_error`` — never Rich tracebacks.
app = typer.Typer(
    no_args_is_help=True,
    help="HomeCloud command-line interface",
    pretty_exceptions_enable=False,
)
configure_app = typer.Typer(help="Set up Access Keys and profiles")
config_app = typer.Typer(help="Show current configuration")
accounts_app = typer.Typer(help="Account commands")
apps_app = typer.Typer(help="Application commands")
queues_app = typer.Typer(help="Queue commands")
mq_app = typer.Typer(help="Message queue commands")

so_app = typer.Typer(help="Object storage commands")
fn_app = typer.Typer(help="Functions commands")
mail_app = typer.Typer(help="Mail commands")
ir_app = typer.Typer(help="Image Registry (IR) commands")
billing_app = typer.Typer(help="Billing commands")
usage_app = typer.Typer(help="Usage meter commands")
monitoring_app = typer.Typer(help="Monitoring commands")
domains_app = typer.Typer(help="Domains and hosted DNS commands")
containers_app = typer.Typer(help="Managed Containers (Services / Tasks / Logs)")
tasks_app = typer.Typer(
    help="Tasks: full tracker management (search, assign, comment, labels, archive, share)"
)
diagrams_app = typer.Typer(
    help="Diagrams: list/get/create/patch (user JWT or user-bound Access Key SigV1)"
)
secrets_app = typer.Typer(
    help="Secrets: create/list (Access Key SigV1) + get/put/set values (Access Key data plane)"
)
mcp_app = typer.Typer(
    help="Remote MCP helpers: export Console JWT for Cursor/Claude (never commit the token)"
)

app.add_typer(configure_app, name="configure")
app.add_typer(config_app, name="config")
app.add_typer(accounts_app, name="accounts")
app.add_typer(apps_app, name="apps")
app.add_typer(queues_app, name="queues")
app.add_typer(mq_app, name="mq")
app.add_typer(so_app, name="so")
app.add_typer(fn_app, name="fn")
app.add_typer(mail_app, name="mail")
app.add_typer(ir_app, name="ir")
app.add_typer(usage_app, name="usage")
app.add_typer(billing_app, name="billing")
app.add_typer(monitoring_app, name="monitoring")
app.add_typer(domains_app, name="domains")
app.add_typer(containers_app, name="containers")
app.add_typer(tasks_app, name="tasks")
app.add_typer(diagrams_app, name="diagrams")
app.add_typer(secrets_app, name="secrets")
app.add_typer(mcp_app, name="mcp")

from homecloud_cli.tasks_cmd import register_tasks_commands  # noqa: E402

register_tasks_commands(tasks_app)

# Identity / IAM command groups (own modules; registered here to keep cli.py edits minimal).
from homecloud_cli.access_keys_cmd import register_access_keys_commands  # noqa: E402
from homecloud_cli.iam_cmd import register_iam_commands  # noqa: E402
from homecloud_cli.me_cmd import register_me_commands  # noqa: E402
from homecloud_cli.ops_cmd import register_ops_commands  # noqa: E402
from homecloud_cli.users_cmd import register_users_commands  # noqa: E402

register_me_commands(app)
register_access_keys_commands(app)
register_iam_commands(app)
register_users_commands(app)
register_ops_commands(app)


def _profile_option(profile: Optional[str]) -> str | None:
    return profile


def _client(
    profile: Optional[str],
    *,
    mfa_code: Optional[str] = None,
    interactive_mfa: bool = True,
    allow_missing_profile: bool = False,
) -> HomeCloudClient:
    from homecloud_sdk import HomeCloudClient

    from homecloud_cli.prompts import select_mfa_method

    def _choose_mfa(methods: list[str], passkeys: list[dict] | None) -> str:
        return select_mfa_method(methods, passkeys=passkeys)

    return HomeCloudClient(
        profile=profile,
        mfa_code=mfa_code,
        interactive_mfa=interactive_mfa,
        mfa_prompt=lambda msg: typer.prompt(msg),
        mfa_choose_method=_choose_mfa if interactive_mfa else None,
        allow_missing_profile=allow_missing_profile,
    )


def _run_browser_login(client: HomeCloudClient, *, mfa_token: str | None = None) -> None:
    if mfa_token:
        typer.echo("Opening browser for passkey…")
    else:
        typer.echo("Opening browser...")

    def _on_waiting(uri: str) -> None:
        if mfa_token:
            typer.echo("Complete passkey authentication in your browser (password already verified).")
        else:
            typer.echo("Complete authentication in your browser.")
        typer.echo(f"  {uri}")
        typer.echo("Waiting for authentication...")

    client.login_browser(open_browser=True, on_waiting=_on_waiting, mfa_token=mfa_token)


def _output_option(output: str) -> str:
    normalized = output.lower()
    if normalized not in {"table", "json", "yaml", "jsonl"}:
        raise typer.BadParameter("output must be table, json, yaml, or jsonl")
    return normalized


def _repair_powershell_json(raw: str) -> str:
    """Quote bare keys/values when PowerShell strips JSON double quotes from argv."""
    inner = raw.strip()
    if not (inner.startswith("{") and inner.endswith("}")):
        return inner
    inner = re.sub(r"([{,]\s*)([A-Za-z_][\w-]*)(\s*:)", r'\1"\2"\3', inner)
    inner = re.sub(r'(:\s*)([A-Za-z_][\w-]*)(\s*[,}])', r'\1"\2"\3', inner)
    return inner


def _parse_mq_body(raw: str) -> dict[str, Any] | list[Any]:
    last_exc: json.JSONDecodeError | None = None
    for candidate in (raw, _repair_powershell_json(raw)):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError as exc:
            last_exc = exc
            continue
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            if not parsed:
                raise typer.BadParameter("--body batch array must contain 1–10 messages")
            if len(parsed) > 10:
                raise typer.BadParameter("--body batch array supports at most 10 messages")
            return parsed
        raise typer.BadParameter("--body must be a JSON object or array")
    assert last_exc is not None
    raise last_exc


def _load_mq_body(body: str, body_file: Path | None) -> dict[str, Any] | list[Any]:
    if body_file is not None:
        return _parse_mq_body(body_file.read_text(encoding="utf-8"))
    return _parse_mq_body(body)


def _mq_body_error_message(exc: json.JSONDecodeError) -> str:
    return (
        f"Invalid JSON in --body: {exc.msg}\n"
        'PowerShell: --body "{`"hello`":`"world`"}"  '
        'or --body ''{"hello":"world"}'''
    )


def _format_error(exc: Exception) -> str:
    if isinstance(exc, HomeCloudError):
        if exc.status_code == 404 and isinstance(exc.detail, str):
            return exc.detail
        if exc.detail is not None and exc.detail != str(exc):
            if isinstance(exc.detail, str):
                return exc.detail
            return f"{exc} — {exc.detail}"
    return str(exc)


def _is_cancelled(exc: BaseException) -> bool:
    return isinstance(exc, HomeCloudError) and str(exc) == "Cancelled"


def _print_error(message: str) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)


def _handle_error(exc: Exception) -> None:
    """Print a managed error and exit. Never re-raises the original exception."""
    if not _is_cancelled(exc):
        _print_error(_format_error(exc))
    raise typer.Exit(code=1)


# Expected failures — show the message as-is (no "Unexpected error" prefix).
_MANAGED_EXCEPTIONS = (
    HomeCloudError,
    FileNotFoundError,
    NotADirectoryError,
    PermissionError,
    TimeoutError,
    ValueError,
    OSError,
    json.JSONDecodeError,
)


# Typer vendors Click as ``typer._click``. Its exception classes are *not*
# subclasses of the separately-installed ``click`` package, so isinstance
# checks must cover both (standalone builds use Typer's Click).
_TyperClick = typer._click
_typer_exc = getattr(_TyperClick, "exceptions", None)
_CLICK_EXIT = tuple(
    t
    for t in (
        typer.Exit,
        getattr(_typer_exc, "Exit", None),
    )
    if t is not None
)
_CLICK_EXCEPTION = tuple(
    t
    for t in (getattr(_TyperClick, "ClickException", None),)
    if t is not None
)
_CLICK_ABORT = tuple(
    t
    for t in (getattr(_typer_exc, "Abort", None),)
    if t is not None
)
_NO_ARGS_IS_HELP = getattr(_typer_exc, "NoArgsIsHelpError", type(None))


def _exit_with_error(exc: BaseException) -> None:
    """Top-level handler for *all* commands: short message, never a traceback.

    Set ``HOMECLOUD_DEBUG=1`` to re-raise unexpected errors with a full traceback.
    """
    if isinstance(exc, _CLICK_EXIT):
        code = getattr(exc, "exit_code", None)
        raise SystemExit(0 if code is None else code)
    if isinstance(exc, SystemExit):
        raise exc
    # ``no_args_is_help``: Rich help is already printed via ctx.get_help();
    # treat as a clean exit (not an error / PyInstaller crash).
    if isinstance(exc, _NO_ARGS_IS_HELP):
        raise SystemExit(0)
    if isinstance(exc, _CLICK_EXCEPTION):
        # BadParameter, UsageError, etc. — Click's own one-line messages
        exc.show()
        raise SystemExit(exc.exit_code)
    if isinstance(exc, (*_CLICK_ABORT, KeyboardInterrupt)):
        _print_error("Aborted.")
        raise SystemExit(130 if isinstance(exc, KeyboardInterrupt) else 1)
    if _is_cancelled(exc):
        # questionary already printed "Cancelled by user"
        raise SystemExit(1)
    if os.environ.get("HOMECLOUD_DEBUG") and not isinstance(exc, _MANAGED_EXCEPTIONS):
        raise exc
    if isinstance(exc, HomeCloudError):
        _print_error(_format_error(exc))
    elif isinstance(exc, _MANAGED_EXCEPTIONS):
        text = str(exc).strip()
        if text:
            _print_error(text)
    elif isinstance(exc, Exception):
        text = str(exc).strip() or type(exc).__name__
        _print_error(f"Unexpected error: {text}")
        _print_error("Run with HOMECLOUD_DEBUG=1 for a full traceback.")
    else:
        _print_error(f"Unexpected error: {exc}")
    raise SystemExit(1)


def version_callback(value: bool) -> None:
    if value:
        typer.echo(_version_line())
        raise typer.Exit()


def _version_line() -> str:
    import platform
    import sys

    runtime = "standalone" if getattr(sys, "frozen", False) else "source"
    return f"homecloud {__version__} ({platform.system().lower()}-{platform.machine()}, {runtime})"


@app.command("version")
def version_cmd(
    check: Annotated[
        bool,
        typer.Option("--check", help="Check whether a newer release is available"),
    ] = False,
) -> None:
    """Show CLI version and build metadata."""
    typer.echo(_version_line())
    if check:
        from homecloud_cli.update import check_for_update

        try:
            info = check_for_update()
        except HomeCloudError as exc:
            _handle_error(exc)
        if info.update_available:
            typer.echo(f"Update available: {info.current} → {info.latest}")
            typer.echo("Run: homecloud update")
            raise typer.Exit(code=2)
        typer.echo(f"Up to date (latest {info.latest})")


@app.command("update")
def update_cmd(
    check: Annotated[
        bool,
        typer.Option("--check", help="Only check for a newer release; do not install"),
    ] = False,
    version: Annotated[
        Optional[str],
        typer.Option(
            "--version",
            "-v",
            help="Install a specific release (e.g. 0.2.32 or v0.2.32). Default: latest",
        ),
    ] = None,
) -> None:
    """Check for or install a HomeCloud CLI standalone binary release.

    Always writes to the default install directory (same as the installer), even
    when launched from a Downloads copy of the binary.
    """
    from homecloud_cli.update import check_for_update, install_version

    if check and version:
        raise typer.BadParameter("Use either --check or --version, not both")

    if check:
        try:
            info = check_for_update()
        except HomeCloudError as exc:
            _handle_error(exc)
        if info.update_available:
            typer.echo(f"Update available: {info.current} → {info.latest}")
            raise typer.Exit(code=2)
        typer.echo(f"Already up to date ({info.current}).")
        return

    try:
        if version is None:
            typer.echo("Checking for updates…")
            result = install_version("latest")
        else:
            typer.echo(f"Installing {version}…")
            result = install_version(version)
    except HomeCloudError as exc:
        _handle_error(exc)

    if not result.changed:
        typer.echo(f"Already up to date ({result.version}).")
    else:
        typer.echo(f"Installed homecloud {result.version}")
        typer.echo(f"Location: {result.path}")
        if result.path_updated:
            typer.echo("PATH updated — open a new terminal to use `homecloud`.")


@app.command("install")
def install_cmd(
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Replace the installed binary even if the same or a newer version is present",
        ),
    ] = False,
) -> None:
    """Install this standalone binary into the default location and user PATH.

    On Windows, double-clicking the downloaded exe from Explorer also runs this
    flow. From a terminal with no arguments, the CLI shows help instead.
    """
    from homecloud_cli.bootstrap import print_cli_install_result
    from homecloud_cli.update import install_from_running_binary

    try:
        result = install_from_running_binary(force=force)
    except HomeCloudError as exc:
        _handle_error(exc)
    print_cli_install_result(result)


@app.command("uninstall")
def uninstall_cmd(
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Do not prompt for confirmation"),
    ] = False,
) -> None:
    """Remove the standalone CLI binary and its User PATH entry.

    Does not delete saved credentials or config (``~/.homecloud`` / ``%USERPROFILE%\\.homecloud``).
    """
    from homecloud_cli.update import install_target_path, uninstall_standalone

    target = install_target_path()
    if not yes:
        typer.echo(f"This will remove the HomeCloud CLI binary at:\n  {target}")
        typer.echo("Credentials/config are kept.")
        confirm = typer.confirm("Continue?", default=False)
        if not confirm:
            typer.echo("Cancelled.")
            raise typer.Exit(code=1)

    try:
        result = uninstall_standalone()
    except HomeCloudError as exc:
        _handle_error(exc)

    if result.removed_paths:
        typer.echo("Removed:")
        for path in result.removed_paths:
            typer.echo(f"  {path}")
    if result.path_updated:
        typer.echo("Removed install directory from User PATH.")
    if result.running_binary_deferred:
        typer.echo(
            "Note: the running executable was renamed; close this terminal so Windows "
            "can finish cleanup."
        )
    typer.echo("HomeCloud CLI uninstalled.")
    if result.path_updated:
        typer.echo("Open a new terminal for PATH changes to take effect.")


@app.callback()
def main_callback(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Show version and exit",
            callback=version_callback,
            is_eager=True,
        ),
    ] = False,
    profile: Annotated[
        Optional[str],
        typer.Option(
            "--profile",
            "-p",
            help=(
                "Credentials profile name. When set, HOMECLOUD_ACCESS_KEY_ID/"
                "HC_ACCESS_KEY_ID env keys are ignored."
            ),
        ),
    ] = None,
    access_key_id: Annotated[
        Optional[str],
        typer.Option(
            "--access-key-id",
            help="Access Key ID (explicit flag; overrides --profile and env keys)",
        ),
    ] = None,
    secret_access_key: Annotated[
        Optional[str],
        typer.Option(
            "--secret-access-key",
            help="Secret Access Key (explicit flag; overrides --profile and env keys)",
        ),
    ] = None,
    apex: Annotated[
        Optional[str],
        typer.Option(
            "--apex",
            envvar="HOMECLOUD_APEX",
            help="Platform apex domain (e.g. holab.abrdns.com)",
        ),
    ] = None,
) -> None:
    import os

    from homecloud_core.env import set_cli_credentials

    # Credential precedence (see homecloud_core.credential_resolution):
    #   explicit flags > --profile / HOMECLOUD_PROFILE > env access keys > default profile.
    # Flags are kept in-process (not in os.environ) so an env var never looks like a flag.
    # Always (re)set so state cannot leak between in-process invocations.
    set_cli_credentials(access_key_id, secret_access_key)
    if profile:
        os.environ["HOMECLOUD_PROFILE"] = profile
    if apex is not None:
        os.environ["HOMECLOUD_APEX"] = apex


@configure_app.callback(invoke_without_command=True)
def configure_wizard(
    ctx: typer.Context,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    set_default: Annotated[
        bool,
        typer.Option(
            "--set-default",
            help="Make this profile the default (otherwise only if no default exists yet)",
        ),
    ] = False,
) -> None:
    if ctx.invoked_subcommand is not None:
        return

    from homecloud_core.env import env_profile

    profile_name = profile or env_profile() or DEFAULT_PROFILE
    typer.echo(f"Configuring profile: {profile_name}")

    access_key_id = typer.prompt("Access Key ID")
    secret_access_key = typer.prompt("Secret Access Key", hide_input=True)

    from homecloud_sdk import HomeCloudClient

    make_default = _should_make_default(set_default)
    # The profile is being created/updated here, so it may not exist yet.
    client = HomeCloudClient(profile=profile_name, allow_missing_profile=True)
    client.configure(
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        make_default=make_default,
    )
    typer.echo("Configuration saved.")
    _echo_default_profile(profile_name, made_default=make_default)


def _should_make_default(set_default: bool) -> bool:
    """Only (re)assign the default profile if asked or none exists yet."""
    from homecloud_core.config import current_default_profile

    return set_default or current_default_profile() is None


def _echo_default_profile(profile_name: str, *, made_default: bool) -> None:
    from homecloud_core.config import current_default_profile

    default = current_default_profile() or profile_name
    if made_default:
        typer.echo(f"Default profile: {default}")
    else:
        typer.echo(
            f"Default profile: {default} (unchanged). "
            f"To make '{profile_name}' the default: homecloud configure --profile "
            f"{profile_name} --set-default"
        )


@configure_app.command("import")
def configure_import(
    file: Annotated[Path, typer.Argument(help="Credentials JSON from Console")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    set_default: Annotated[
        bool,
        typer.Option(
            "--set-default",
            help="Make this profile the default (otherwise only if no default exists yet)",
        ),
    ] = False,
) -> None:
    from homecloud_core.env import env_profile
    from homecloud_sdk import HomeCloudClient

    raw = json.loads(file.read_text(encoding="utf-8"))
    profile_name = profile or env_profile() or DEFAULT_PROFILE
    make_default = _should_make_default(set_default)
    client = HomeCloudClient(profile=profile_name, allow_missing_profile=True)
    client.import_credentials(raw, make_default=make_default)
    typer.echo("Credentials imported.")
    _echo_default_profile(profile_name, made_default=make_default)


@config_app.callback(invoke_without_command=True)
def config_default(
    ctx: typer.Context,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="Output format")] = "table",
) -> None:
    """Show configuration when no subcommand is given (same as ``config show``)."""
    if ctx.invoked_subcommand is not None:
        return
    config_show(profile=profile, output=output)


@config_app.command("show")
def config_show(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="Output format")] = "table",
) -> None:
    try:
        summary = _client(profile).config_summary()
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(summary, output_format=_output_option(output))


@app.command("login")
def login(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    account: Annotated[
        Optional[str], typer.Option("--account", help="Account number or alias")
    ] = None,
    username: Annotated[Optional[str], typer.Option(help="Console username")] = None,
    password: Annotated[Optional[str], typer.Option(help="Password", hide_input=True)] = None,
    mfa_code: Annotated[
        Optional[str],
        typer.Option("--mfa-code", help="TOTP or backup code (non-interactive MFA)"),
    ] = None,
    browser: Annotated[
        bool,
        typer.Option("--browser", help="Open Console in a browser (passkeys / security keys)"),
    ] = False,
) -> None:
    """Sign in to the Console API (JWT). Interactive menus for login mode and MFA method.

    Identity Reset Phase 1d: login is Account (number|alias) -> Username -> Password
    -> MFA. ``--account`` is required for terminal login; browser login resolves it
    on the Console login page instead.
    """
    from homecloud_cli.prompts import is_interactive, select_login_mode
    from homecloud_core.mfa import PreferBrowserLogin

    try:
        # Login may target a profile that has no Access Key yet (JWT-only profile).
        client = _client(profile, mfa_code=mfa_code, allow_missing_profile=True)
        use_browser = browser

        # Interactive: arrow-key choose terminal vs browser (unless flags already decided).
        if (
            not use_browser
            and mfa_code is None
            and is_interactive()
            and account is None
            and username is None
            and password is None
        ):
            use_browser = select_login_mode(default="terminal") == "browser"

        if use_browser:
            _run_browser_login(client)
        else:
            try:
                client.login(
                    account or typer.prompt("Account (number or alias)"),
                    username or typer.prompt("Username"),
                    password or typer.prompt("Password", hide_input=True),
                    mfa_code=mfa_code,
                )
            except PreferBrowserLogin as exc:
                typer.echo("Switching to browser for passkey / security key…")
                _run_browser_login(client, mfa_token=exc.mfa_token)
    except HomeCloudError as exc:
        _handle_error(exc)
    typer.echo("✓ Logged in")


def _session_access_token(profile: Optional[str]) -> str:
    from homecloud_core.session import get_access_token

    name = profile or DEFAULT_PROFILE
    token = get_access_token(name)
    if not token:
        typer.echo(
            "No Console JWT in session. Run: homecloud login   "
            "(then export for Cursor/Claude — do not commit the token).",
            err=True,
        )
        raise typer.Exit(1)
    return token


@mcp_app.command("print-token")
def mcp_print_token(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Print the Console JWT from ``~/.homecloud/session`` (stdout only).

    Use with Remote MCP: set ``HC_ACCESS_TOKEN`` from this value in the shell that
    starts Cursor/Claude. Prefer ``homecloud mcp env``. Never put the JWT in git.
    """
    typer.echo(_session_access_token(profile))


@mcp_app.command("token")
def mcp_token(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    shell: Annotated[
        str,
        typer.Option(help="Shell syntax for export snippet: bash|powershell|cmd|raw"),
    ] = "raw",
) -> None:
    """Exchange a user-bound Access Key (SigV1) for a short-lived MCP Bearer JWT.

    Requires ``homecloud configure`` Access Key credentials (not a service account).
    Use for agents that cannot run interactive ``homecloud login``.
    """
    try:
        client = _client(profile)
        if not getattr(client._ctx, "has_access_key", False):  # noqa: SLF001
            typer.echo(
                "No Access Key in profile. Run: homecloud configure  (user-bound key)",
                err=True,
            )
            raise typer.Exit(1)
        account_id = client._ctx.account_id()  # noqa: SLF001
        data = client._ctx.transport.console_signed_request(  # noqa: SLF001
            "POST",
            "mcp/token",
            account_id,
        )
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    token = (data or {}).get("access_token")
    if not token:
        typer.echo("mcp/token response missing access_token", err=True)
        raise typer.Exit(1)
    kind = (shell or "raw").strip().lower()
    if kind in ("powershell", "pwsh", "ps"):
        typer.echo(f'$env:HC_ACCESS_TOKEN = "{token}"')
    elif kind in ("cmd", "bat", "windows-cmd"):
        typer.echo(f"set HC_ACCESS_TOKEN={token}")
    elif kind in ("bash", "zsh", "sh", "export"):
        typer.echo(f"export HC_ACCESS_TOKEN={token}")
    else:
        typer.echo(token)


@mcp_app.command("env")
def mcp_env(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    shell: Annotated[
        str,
        typer.Option(help="Shell syntax: bash|powershell|cmd"),
    ] = "bash",
    persist: Annotated[
        bool,
        typer.Option(
            "--persist",
            help="Also write HC_ACCESS_TOKEN to the user environment (Windows) or ~/.config/homecloud/mcp.env",
        ),
    ] = False,
) -> None:
    """Print a shell snippet that exports ``HC_ACCESS_TOKEN`` for Remote MCP clients.

    With ``--persist`` on Windows, also sets the User env var so Cursor picks it up
    after a full IDE restart (process env alone is not enough when Cursor was already open).
    """
    token = _session_access_token(profile)
    kind = (shell or "bash").strip().lower()
    if kind in ("powershell", "pwsh", "ps"):
        typer.echo(f'$env:HC_ACCESS_TOKEN = "{token}"')
    elif kind in ("cmd", "bat", "windows-cmd"):
        typer.echo(f"set HC_ACCESS_TOKEN={token}")
    else:
        # bash / zsh / fish-compatible export
        typer.echo(f"export HC_ACCESS_TOKEN={token}")

    if persist:
        import os
        import sys
        from pathlib import Path

        if sys.platform == "win32":
            try:
                import winreg

                key = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Environment",
                    0,
                    winreg.KEY_SET_VALUE,
                )
                try:
                    winreg.SetValueEx(key, "HC_ACCESS_TOKEN", 0, winreg.REG_SZ, token)
                finally:
                    winreg.CloseKey(key)
                # Broadcast so new processes see the change without logoff.
                try:
                    import ctypes

                    HWND_BROADCAST = 0xFFFF
                    WM_SETTINGCHANGE = 0x001A
                    ctypes.windll.user32.SendMessageW(
                        HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment"
                    )
                except Exception:
                    pass
                typer.echo(
                    "# Persisted HC_ACCESS_TOKEN to Windows User env — fully restart Cursor/Claude.",
                    err=True,
                )
            except OSError as exc:
                typer.echo(f"Failed to persist User env: {exc}", err=True)
                raise typer.Exit(1) from exc
        else:
            path = Path.home() / ".config" / "homecloud" / "mcp.env"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"HC_ACCESS_TOKEN={token}\n", encoding="utf-8")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            typer.echo(
                f"# Persisted to {path} — source it before starting the IDE, or restart the IDE.",
                err=True,
            )



@accounts_app.command("list")
def accounts_list(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "table",
) -> None:
    try:
        items = _client(profile).accounts.list()
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(items, output_format=_output_option(output), columns=["name", "slug", "status"])


@accounts_app.command("switch")
def accounts_switch(
    account_ref: Annotated[str, typer.Argument(help="Account name or slug")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    try:
        _client(profile).accounts.switch(account_ref)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    typer.echo(f"Switched to account: {account_ref}")


@apps_app.command("list")
def apps_list(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "table",
) -> None:
    try:
        items = _client(profile).apps.list()
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(items, output_format=_output_option(output), columns=["name", "slug", "status"])


@queues_app.command("list")
def queues_list(
    live: Annotated[bool, typer.Option("--live", help="Include live depth/inflight/DLQ stats")] = False,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "table",
) -> None:
    """List queues (Access Key SigV1 preferred; falls back to console JWT)."""
    try:
        items = _client(profile).queues.list(live=live)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    columns = ["name", "status"]
    if live:
        columns = ["name", "status", "messages", "inflight", "dlq_messages"]
    emit(items, output_format=_output_option(output), columns=columns)


@queues_app.command("get")
def queues_get(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "json",
) -> None:
    try:
        result = _client(profile).queues.get(queue_name)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


def _confirm_destructive(prompt: str, yes: bool) -> None:
    """Require ``--yes`` or an interactive confirmation; otherwise exit 1."""
    if yes:
        return
    if not typer.confirm(prompt, default=False):
        typer.echo("Cancelled.")
        raise typer.Exit(code=1)


@queues_app.command("create")
def queues_create(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    max_message_size: Annotated[
        Optional[int],
        typer.Option("--max-message-size", min=1024, max=2_621_440, help="Max message size in bytes"),
    ] = None,
    visibility_timeout: Annotated[
        Optional[int],
        typer.Option("--visibility-timeout", min=1, max=43_200, help="Visibility timeout (seconds)"),
    ] = None,
    max_receive_count: Annotated[
        Optional[int],
        typer.Option("--max-receive-count", min=0, max=1000, help="Receives before DLQ (0 = off)"),
    ] = None,
    message_retention: Annotated[
        Optional[int],
        typer.Option("--message-retention", min=60, max=1_209_600, help="Message retention (seconds)"),
    ] = None,
    project_id: Annotated[Optional[str], typer.Option("--project-id", help="Project UUID")] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "json",
) -> None:
    """Create a queue (requires resources.create)."""
    try:
        result = _client(profile).queues.create(
            queue_name,
            max_message_size=max_message_size,
            visibility_timeout_seconds=visibility_timeout,
            max_receive_count=max_receive_count,
            message_retention_seconds=message_retention,
            project_id=project_id,
        )
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


@queues_app.command("update")
def queues_update(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    max_message_size: Annotated[
        Optional[int],
        typer.Option("--max-message-size", min=1024, max=2_621_440, help="Max message size in bytes"),
    ] = None,
    visibility_timeout: Annotated[
        Optional[int],
        typer.Option("--visibility-timeout", min=1, max=43_200, help="Visibility timeout (seconds)"),
    ] = None,
    max_receive_count: Annotated[
        Optional[int],
        typer.Option("--max-receive-count", min=0, max=1000, help="Receives before DLQ (0 = off)"),
    ] = None,
    message_retention: Annotated[
        Optional[int],
        typer.Option("--message-retention", min=60, max=1_209_600, help="Message retention (seconds)"),
    ] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "json",
) -> None:
    """Update queue attributes (requires resources.update; pass at least one option)."""
    try:
        result = _client(profile).queues.update(
            queue_name,
            max_message_size=max_message_size,
            visibility_timeout_seconds=visibility_timeout,
            max_receive_count=max_receive_count,
            message_retention_seconds=message_retention,
        )
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


@queues_app.command("delete")
def queues_delete(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not prompt for confirmation")] = False,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Delete a queue and its messages (requires resources.delete)."""
    _confirm_destructive(f"Delete queue {queue_name!r}? This cannot be undone.", yes)
    try:
        _client(profile).queues.delete(queue_name)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    typer.echo(f"Deleted queue {queue_name}")


@mq_app.command("send")
def mq_send(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    body: Annotated[
        str,
        typer.Option(help="JSON message body (object) or batch array (1–10 messages)"),
    ] = "{}",
    body_file: Annotated[
        Optional[Path],
        typer.Option("--body-file", help="Read JSON message body from a file", exists=True, readable=True),
    ] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "json",
) -> None:
    try:
        payload = _load_mq_body(body, body_file)
        result = _client(profile).mq.send(queue_name, payload)
    except json.JSONDecodeError as exc:
        _handle_error(HomeCloudError(_mq_body_error_message(exc)))
    except HomeCloudError as exc:
        if exc.status_code == 404 and exc.detail == "Queue not found":
            _handle_error(
                HomeCloudError(
                    f"Queue '{queue_name}' not found. "
                    "Create it in the console (Queues) or check the name with: homecloud queues list"
                )
            )
        _handle_error(exc)
    except (FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


@mq_app.command("receive")
def mq_receive(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    max_messages: Annotated[int, typer.Option(help="Max messages (1-10)")] = 1,
    wait_seconds: Annotated[int, typer.Option(help="Long-poll wait (1-30s)")] = 20,
    delete: Annotated[
        bool,
        typer.Option("--delete", help="Ack/delete immediately (skip visibility/inflight)"),
    ] = False,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "json",
) -> None:
    try:
        items = _client(profile).mq.receive(
            queue_name,
            max_messages=max_messages,
            wait_seconds=wait_seconds,
            delete=delete,
        )
    except HomeCloudError as exc:
        if exc.status_code == 404 and exc.detail == "Queue not found":
            _handle_error(
                HomeCloudError(
                    f"Queue '{queue_name}' not found. "
                    "Create it in the console (Queues) or check the name with: homecloud queues list"
                )
            )
        _handle_error(exc)
    except (FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(items, output_format=_output_option(output))


def _mq_queue_not_found(exc: HomeCloudError, queue_name: str) -> bool:
    return exc.status_code == 404 and exc.detail == "Queue not found"


@mq_app.command("delete")
def mq_delete(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    sequence: Annotated[int, typer.Argument(help="Message stream sequence")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    try:
        _client(profile).mq.delete(queue_name, sequence)
    except HomeCloudError as exc:
        if _mq_queue_not_found(exc, queue_name):
            _handle_error(
                HomeCloudError(
                    f"Queue '{queue_name}' not found. "
                    "Create it in the console (Queues) or check the name with: homecloud queues list"
                )
            )
        _handle_error(exc)
    except (FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    typer.echo("deleted")


@mq_app.command("purge")
def mq_purge(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    try:
        _client(profile).mq.purge(queue_name)
    except HomeCloudError as exc:
        if _mq_queue_not_found(exc, queue_name):
            _handle_error(
                HomeCloudError(
                    f"Queue '{queue_name}' not found. "
                    "Create it in the console (Queues) or check the name with: homecloud queues list"
                )
            )
        _handle_error(exc)
    except (FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    typer.echo("purged")


@mq_app.command("receive-dlq")
def mq_receive_dlq(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    max_messages: Annotated[int, typer.Option(help="Max messages (1-10)")] = 1,
    wait_seconds: Annotated[int, typer.Option(help="Long-poll wait (1-30s)")] = 20,
    delete: Annotated[
        bool,
        typer.Option("--delete", help="Ack/delete immediately (skip visibility/inflight)"),
    ] = False,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "json",
) -> None:
    try:
        items = _client(profile).mq.receive_dlq(
            queue_name,
            max_messages=max_messages,
            wait_seconds=wait_seconds,
            delete=delete,
        )
    except HomeCloudError as exc:
        if _mq_queue_not_found(exc, queue_name):
            _handle_error(
                HomeCloudError(
                    f"Queue '{queue_name}' not found. "
                    "Create it in the console (Queues) or check the name with: homecloud queues list"
                )
            )
        _handle_error(exc)
    except (FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(items, output_format=_output_option(output))


@mq_app.command("delete-dlq")
def mq_delete_dlq(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    sequence: Annotated[int, typer.Argument(help="DLQ message stream sequence")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    try:
        _client(profile).mq.delete_dlq(queue_name, sequence)
    except HomeCloudError as exc:
        if _mq_queue_not_found(exc, queue_name):
            _handle_error(
                HomeCloudError(
                    f"Queue '{queue_name}' not found. "
                    "Create it in the console (Queues) or check the name with: homecloud queues list"
                )
            )
        _handle_error(exc)
    except (FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    typer.echo("deleted")


@mq_app.command("purge-dlq")
def mq_purge_dlq(
    queue_name: Annotated[str, typer.Argument(help="Queue name")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    try:
        _client(profile).mq.purge_dlq(queue_name)
    except HomeCloudError as exc:
        if _mq_queue_not_found(exc, queue_name):
            _handle_error(
                HomeCloudError(
                    f"Queue '{queue_name}' not found. "
                    "Create it in the console (Queues) or check the name with: homecloud queues list"
                )
            )
        _handle_error(exc)
    except (FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    typer.echo("purged")


def _secrets_format_option(value: str) -> Literal["json", "env", "yaml"]:
    normalized = value.strip().lower()
    if normalized not in {"json", "env", "yaml"}:
        raise typer.BadParameter("format must be one of: json, env, yaml")
    return normalized  # type: ignore[return-value]


def _parse_secret_pairs(pairs: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for pair in pairs:
        eq = pair.find("=")
        if eq <= 0:
            raise HomeCloudError(f"expected KEY=VALUE, got: {pair!r}")
        key = pair[:eq].strip()
        if not key:
            raise HomeCloudError(f"empty key in: {pair!r}")
        values[key] = pair[eq + 1 :]
    return values


@secrets_app.command("list")
def secrets_list(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List secrets metadata (no values; requires secrets.read)."""
    try:
        items = _client(profile).secrets.list()
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(
        items,
        output_format=_output_option(output),
        columns=["name", "status", "version", "description", "updated_at"],
    )


@secrets_app.command("describe")
def secrets_describe(
    name: Annotated[str, typer.Argument(help="Secret name")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="json|table|yaml")] = "json",
) -> None:
    """Show secret metadata: version, key names, size (no values; requires secrets.read)."""
    try:
        result = _client(profile).secrets.get_metadata(name)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


@secrets_app.command("delete")
def secrets_delete(
    name: Annotated[str, typer.Argument(help="Secret name")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not prompt for confirmation")] = False,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Delete a secret and all its values (requires secrets.delete)."""
    _confirm_destructive(f"Delete secret {name!r}? This cannot be undone.", yes)
    try:
        _client(profile).secrets.delete(name)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    typer.echo(f"Deleted secret {name}")


@secrets_app.command("create")
def secrets_create(
    name: Annotated[str, typer.Argument(help="Secret name")],
    pairs: Annotated[
        Optional[list[str]],
        typer.Argument(help="Optional initial KEY=VALUE pairs"),
    ] = None,
    description: Annotated[
        Optional[str],
        typer.Option("--description", "-d", help="Optional description"),
    ] = None,
    format: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="Input format when using --file: json | env | yaml",
        ),
    ] = "env",
    file: Annotated[
        Optional[Path],
        typer.Option(
            "--file",
            help="Seed values from file",
            exists=True,
            readable=True,
        ),
    ] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format for create response")] = "json",
) -> None:
    """Create a secret (Access Key). Optionally seed initial values."""
    from homecloud_sdk.secret_formats import SecretFormatError, parse_secret_format

    try:
        values: dict[str, str] | None = None
        if file is not None and pairs:
            raise HomeCloudError("pass either KEY=VALUE pairs or --file, not both")
        if file is not None:
            fmt = _secrets_format_option(format)
            raw = file.read_text(encoding="utf-8")
            values = parse_secret_format(fmt, raw)
            if not values:
                raise HomeCloudError("secret create --file requires at least one key/value pair")
        elif pairs:
            values = _parse_secret_pairs(pairs)
        result = _client(profile).secrets.create(
            name,
            values,
            description=description,
        )
        emit(result, output_format=_output_option(output))
    except SecretFormatError as exc:
        _handle_error(HomeCloudError(str(exc)))
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)


@secrets_app.command("get")
def secrets_get(
    name: Annotated[str, typer.Argument(help="Secret name")],
    format: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="Value map format: json | env | yaml (flat string map only)",
        ),
    ] = "json",
    key: Annotated[
        Optional[list[str]],
        typer.Option(
            "--key",
            "-k",
            help="Fetch only these keys (repeatable). Missing key → error.",
        ),
    ] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Fetch secret values (Access Key). Prints the flat key/value map."""
    from homecloud_sdk.secret_formats import SecretFormatError, serialize_secret_format

    try:
        fmt = _secrets_format_option(format)
        result = _client(profile).secrets.get_value(name, *(key or ()))
        values = result.get("values") or {}
        if not isinstance(values, dict):
            raise HomeCloudError("unexpected secrets get response: missing values map")
        text = serialize_secret_format(fmt, {str(k): str(v) for k, v in values.items()})
        sys.stdout.write(text)
    except SecretFormatError as exc:
        _handle_error(HomeCloudError(str(exc)))
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)


@secrets_app.command("put")
def secrets_put(
    name: Annotated[str, typer.Argument(help="Secret name")],
    format: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="Input format: json | env | yaml (flat string map only)",
        ),
    ] = "json",
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Read values from file (default: stdin)", exists=True, readable=True),
    ] = None,
    merge: Annotated[
        bool,
        typer.Option(
            "--merge",
            help="Upsert keys only (create/edit); leave other keys untouched. Default replaces the whole map.",
        ),
    ] = False,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format for put response metadata")] = "json",
) -> None:
    """Write secret values (Access Key). Default replaces the entire map; --merge upserts keys."""
    from homecloud_sdk.secret_formats import SecretFormatError, parse_secret_format

    try:
        fmt = _secrets_format_option(format)
        raw = file.read_text(encoding="utf-8") if file is not None else sys.stdin.read()
        values = parse_secret_format(fmt, raw)
        if not values:
            raise HomeCloudError("secret put requires at least one key/value pair")
        result = _client(profile).secrets.put_value(name, values, merge=merge)
    except SecretFormatError as exc:
        _handle_error(HomeCloudError(str(exc)))
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


@secrets_app.command("set")
def secrets_set(
    name: Annotated[str, typer.Argument(help="Secret name")],
    pairs: Annotated[
        list[str],
        typer.Argument(help="One or more KEY=VALUE pairs to upsert"),
    ],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format for response metadata")] = "json",
) -> None:
    """Upsert one or more KEY=VALUE entries (merge). Other keys are left unchanged."""
    try:
        values = _parse_secret_pairs(pairs)
        if not values:
            raise HomeCloudError("secrets set requires at least one KEY=VALUE")
        result = _client(profile).secrets.put_value(name, values, merge=True)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


def _is_so_uri(target: str) -> bool:
    from homecloud_core.so_paths import is_so_uri

    return is_so_uri(target)


def _parse_so_uri(target: str) -> tuple[str, str]:
    """Return (bucket, key_prefix) from so://bucket/path or bucket/path."""
    from homecloud_core.so_paths import parse_so_uri

    try:
        return parse_so_uri(target)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


def _format_so_uri(bucket: str, key: str = "") -> str:
    from homecloud_core.so_paths import format_so_uri

    return format_so_uri(bucket, key)


def _show_transfer_progress(output: str) -> bool:
    return _output_option(output) != "json"


def _run_so_sync_transfer(
    *,
    label: str,
    action: Literal["upload", "download", "copy"],
    show_progress: bool,
    sync_call: Callable[..., dict[str, int]],
) -> dict[str, Any]:
    from homecloud_cli.transfer_progress import TransferProgress

    progress: TransferProgress | None = None

    def on_transfer_begin(total_bytes: int, files_total: int) -> None:
        nonlocal progress
        if not show_progress:
            return
        progress = TransferProgress(label, action, total_bytes, files_total)
        progress.__enter__()

    def on_bytes(nbytes: int) -> None:
        if progress is not None:
            progress.add_bytes(nbytes)

    def on_file_begin(key: str) -> None:
        if progress is not None:
            progress.file_begin(key)

    def on_file_complete(key: str) -> None:
        if progress is not None:
            progress.file_complete(key)

    def on_skip(key: str) -> None:
        if progress is not None:
            progress.skip(key)

    def on_delete(key: str) -> None:
        if progress is not None:
            progress.delete(key)

    def on_status(msg: str) -> None:
        if not show_progress:
            return
        if progress is not None:
            progress.message(msg)
        else:
            _rich_console(stderr=True).print(f"[cyan]{msg}[/]")

    try:
        return sync_call(
            on_transfer_begin=on_transfer_begin,
            on_bytes=on_bytes,
            on_file_begin=on_file_begin,
            on_transfer=on_file_complete,
            on_skip=on_skip,
            on_delete=on_delete,
            on_status=on_status,
        )
    finally:
        if progress is not None:
            progress.__exit__(None, None, None)


def _run_so_sync(
    client: HomeCloudClient,
    source: str,
    destination: str,
    *,
    delete: bool,
    skip: bool,
    output: str,
    workers: int,
) -> dict[str, Any]:
    show_progress = _show_transfer_progress(output)
    source_is_so = _is_so_uri(source)
    dest_is_so = _is_so_uri(destination)

    if source_is_so and dest_is_so:
        label = f"sync {source} → {destination}"
        action: Literal["upload", "download", "copy"] = "copy"
    elif source_is_so:
        label = f"sync ← {source}"
        action = "download"
    else:
        label = f"sync → {destination}"
        action = "upload"

    def sync_call(**kwargs: Any) -> dict[str, int]:
        return client.so.sync(
            source,
            destination,
            delete=delete,
            skip=skip,
            max_workers=workers,
            **kwargs,
        )

    return _run_so_sync_transfer(
        label=label,
        action=action,
        show_progress=show_progress,
        sync_call=sync_call,
    )


@so_app.command("sync")
def so_sync(
    source: Annotated[
        str,
        typer.Argument(help="Local dir or so://bucket/prefix"),
    ],
    destination: Annotated[
        str,
        typer.Argument(help="Local dir or so://bucket/prefix"),
    ],
    delete: Annotated[
        bool,
        typer.Option(
            "--delete",
            help="Mirror mode: remove extra files on the destination side",
        ),
    ] = False,
    skip: Annotated[
        bool,
        typer.Option(
            "--skip",
            help="Skip files whose size already matches on the destination (default: overwrite)",
        ),
    ] = False,
    workers: Annotated[
        int,
        typer.Option(
            "--workers",
            "-j",
            min=1,
            max=64,
            help=f"Parallel file transfers (default {_SO_DEFAULT_WORKERS})",
        ),
    ] = _SO_DEFAULT_WORKERS,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format (json suppresses live progress)")] = "table",
) -> None:
    """Sync source → destination. Local↔bucket or bucket↔bucket (so:// → so://)."""
    source_is_so = _is_so_uri(source)
    dest_is_so = _is_so_uri(destination)

    if not source_is_so and not dest_is_so:
        raise typer.BadParameter(
            "One or both arguments must be a so:// URI. "
            "Upload: homecloud so sync ./local so://bucket/ "
            "Download: homecloud so sync so://bucket/ ./local "
            "Remote: homecloud so sync so://src/ so://dest/"
        )
    if not source_is_so:
        local_path = Path(source)
        if not local_path.is_dir():
            raise typer.BadParameter(f"Not a directory: {local_path}")

    client = _client(profile)
    try:
        result = _run_so_sync(
            client,
            source,
            destination,
            delete=delete,
            skip=skip,
            output=output,
            workers=workers,
        )
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


@so_app.command("ls-buckets")
def so_ls_buckets(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "table",
) -> None:
    """List storage buckets (Access Key — no login required)."""
    try:
        items = _client(profile).so.list_buckets()
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(items, output_format=_output_option(output), columns=["name", "status"])


@so_app.command("ls")
def so_ls(
    bucket: Annotated[str, typer.Argument(help="Bucket name")],
    prefix: Annotated[str, typer.Option(help="Object key prefix")] = "",
    recursive: Annotated[bool, typer.Option(help="List recursively")] = False,
    name: Annotated[
        Optional[str],
        typer.Option(
            "--name",
            help="Case-insensitive substring filter on object keys (after full pagination)",
        ),
    ] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format")] = "table",
) -> None:
    """List objects in a bucket (data plane — Access Key). Paginates all pages."""
    try:
        items = _client(profile).so.list_all_objects(
            bucket,
            prefix=prefix,
            recursive=recursive,
            include_dirs=not recursive,
        )
        if name:
            needle = name.lower()
            items = [item for item in items if needle in str(item.get("key", "")).lower()]
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(items, output_format=_output_option(output), columns=["key", "size", "last_modified"])


@so_app.command("cp")
def so_cp(
    source: Annotated[str, typer.Argument(help="Local file or so://bucket/key")],
    destination: Annotated[str, typer.Argument(help="so://bucket/key or local file path")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option(help="Output format (json suppresses live progress)")] = "table",
) -> None:
    """Copy a file local ↔ bucket, or server-side SO → SO (same or cross-bucket)."""
    from homecloud_cli.transfer_progress import TransferProgress

    source_is_so = _is_so_uri(source)
    dest_is_so = _is_so_uri(destination)

    if not source_is_so and not dest_is_so:
        raise typer.BadParameter(
            "One argument must be a so:// URI. Upload: homecloud so cp ./local so://bucket/key "
            "Download: homecloud so cp so://bucket/key ./local "
            "Remote: homecloud so cp so://src/key so://dest/key"
        )

    client = _client(profile)
    show_progress = _show_transfer_progress(output)

    try:
        if source_is_so and dest_is_so:
            src_bucket, src_key = _parse_so_uri(source)
            dst_bucket, dst_key = _parse_so_uri(destination)
            if not src_key:
                raise typer.BadParameter("source must be so://bucket/key or bucket/key")
            if not dst_key:
                # Destination is bucket root — keep source basename
                dst_key = src_key.rsplit("/", 1)[-1]
            elif dst_key.endswith("/"):
                dst_key = f"{dst_key}{src_key.rsplit('/', 1)[-1]}"
            source_bucket = src_bucket if src_bucket != dst_bucket else None
            uri = f"{_format_so_uri(src_bucket, src_key)} → {_format_so_uri(dst_bucket, dst_key)}"
            if show_progress:
                typer.echo(f"Copying {uri} (server-side)…")
            result = client.so.copy(
                dst_bucket,
                src_key,
                dst_key,
                source_bucket=source_bucket,
            )
            if show_progress:
                typer.echo("Copied.")
        elif source_is_so:
            bucket_name, object_key = _parse_so_uri(source)
            if not object_key:
                raise typer.BadParameter("source must be so://bucket/key or bucket/key")
            uri = _format_so_uri(bucket_name, object_key)
            dest = Path(destination)
            if dest.exists() and dest.is_dir():
                dest = dest / object_key.rsplit("/", 1)[-1]
            dest.parent.mkdir(parents=True, exist_ok=True)

            file_size = 0
            try:
                meta = client.so.object_metadata(bucket_name, object_key)
                file_size = int(meta.get("size") or 0)
            except HomeCloudError:
                pass

            if show_progress:
                with TransferProgress(f"cp ← {uri}", "download", file_size, 1) as prog:
                    prog.file_begin(object_key)
                    result = client.so.download(
                        bucket_name,
                        object_key,
                        dest_path=dest,
                        on_bytes=prog.add_bytes,
                    )
                    prog.file_complete(object_key)
            else:
                result = client.so.download(bucket_name, object_key, dest_path=dest)
        else:
            local_path = Path(source)
            if not local_path.is_file():
                raise typer.BadParameter(f"Not a file: {local_path}")
            bucket_name, object_key = _parse_so_uri(destination)
            if not object_key:
                raise typer.BadParameter("destination must be so://bucket/key or bucket/key")
            uri = _format_so_uri(bucket_name, object_key)

            if show_progress:
                file_size = local_path.stat().st_size
                with TransferProgress(f"cp → {uri}", "upload", file_size, 1) as prog:
                    prog.file_begin(object_key)
                    result = client.so.upload(
                        bucket_name,
                        local_path.as_posix(),
                        key=object_key,
                        on_bytes=prog.add_bytes,
                    )
                    prog.file_complete(object_key)
            else:
                result = client.so.upload(
                    bucket_name, local_path.as_posix(), key=object_key
                )
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


@so_app.command("rm")
def so_rm(
    uri: Annotated[str, typer.Argument(help="so://bucket/key, so://bucket/, or bucket/prefix/")],
    recursive: Annotated[
        bool,
        typer.Option("--recursive", "-r", help="Delete all objects under bucket or prefix"),
    ] = False,
    workers: Annotated[
        int,
        typer.Option(
            "--workers",
            "-j",
            min=1,
            max=64,
            help=f"Parallel deletes when using --recursive (default {_SO_DEFAULT_WORKERS})",
        ),
    ] = _SO_DEFAULT_WORKERS,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Delete an object, or recursively delete a bucket/prefix."""
    from homecloud_cli.so_progress import SoTransferProgress

    bucket_name, object_key = _parse_so_uri(uri)
    try:
        if recursive:
            scope = _format_so_uri(bucket_name, object_key or "")
            progress: SoTransferProgress | None = None

            def on_begin(total: int) -> None:
                nonlocal progress
                progress = SoTransferProgress(f"delete → {scope}", total)
                progress.__enter__()

            try:
                count = _client(profile).so.delete_recursive(
                    bucket_name,
                    prefix=object_key,
                    max_workers=workers,
                    on_begin=on_begin,
                    on_delete=progress.delete if progress else None,
                )
            finally:
                if progress is not None:
                    progress.__exit__(None, None, None)
            typer.echo(f"Deleted {count} object(s) under {scope}")
            return
        if not object_key:
            raise typer.BadParameter("Object key required unless --recursive is set")
        target = _format_so_uri(bucket_name, object_key)
        with SoTransferProgress(f"delete → {target}", 1) as prog:
            _client(profile).so.delete(bucket_name, object_key)
            prog.delete(target)
        return
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)


@fn_app.command("list")
def fn_list(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List functions (console JWT)."""
    try:
        items = _client(profile).functions.list()
        emit(items, output_format=_output_option(output), columns=["name", "status", "runtime", "function_url"])
    except HomeCloudError as exc:
        _handle_error(exc)


@fn_app.command("get")
def fn_get(
    name: Annotated[str, typer.Argument(help="Function name")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="json|table|yaml")] = "json",
) -> None:
    """Show function details (runtime, handler, limits, latest version; requires function.read)."""
    try:
        emit(_client(profile).functions.get(name), output_format=_output_option(output))
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)


fn_versions_app = typer.Typer(help="Function versions")
fn_app.add_typer(fn_versions_app, name="versions")


@fn_versions_app.command("list")
def fn_versions_list(
    name: Annotated[str, typer.Argument(help="Function name")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List deployed versions of a function (requires function.read)."""
    try:
        items = _client(profile).functions.list_versions(name)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(
        items,
        output_format=_output_option(output),
        columns=["version_number", "id", "runtime", "handler", "lifecycle_state", "is_latest", "created_at"],
    )


@fn_app.command("invoke")
def fn_invoke(
    name: Annotated[str, typer.Argument(help="Function name")],
    payload: Annotated[
        Optional[str],
        typer.Option("--payload", "-p", help="JSON event payload"),
    ] = None,
    payload_file: Annotated[
        Optional[Path],
        typer.Option("--payload-file", help="Path to JSON event file"),
    ] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Invoke via Function URL (Access Key HMAC)."""
    try:
        event: dict[str, Any] = {}
        if payload_file is not None:
            event = json.loads(payload_file.read_text(encoding="utf-8"))
        elif payload:
            event = json.loads(payload)
        result = _client(profile).functions.invoke(name, event)
        emit(result, output_format=_output_option(output))
    except (HomeCloudError, json.JSONDecodeError, OSError) as exc:
        _handle_error(exc)


@fn_app.command("url")
def fn_url(
    name: Annotated[str, typer.Argument(help="Function name")],
    enable: Annotated[bool, typer.Option("--enable", help="Enable Function URL")] = False,
    disable: Annotated[bool, typer.Option("--disable", help="Disable Function URL")] = False,
    public: Annotated[bool, typer.Option("--public", help="Allow anonymous invoke (danger)")] = False,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Show or enable/disable Function URL (console JWT)."""
    try:
        client = _client(profile)
        if enable and disable:
            raise typer.BadParameter("Use either --enable or --disable")
        if enable:
            if public:
                typer.echo("WARNING: This function will be publicly accessible.", err=True)
            result = client.functions.enable_url(name, public=public)
        elif disable:
            result = client.functions.disable_url(name)
        else:
            result = client.functions.url(name)
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@fn_app.command("logs")
def fn_logs(
    name: Annotated[str, typer.Argument(help="Function name")],
    invocation_id: Annotated[
        Optional[str],
        typer.Option("--id", help="Invocation id — print full detail + logs"),
    ] = None,
    follow: Annotated[
        bool,
        typer.Option("--follow", "-f", help="Stream live logs via SSE for --id"),
    ] = False,
    timeout: Annotated[
        float,
        typer.Option("--timeout", help="SSE follow timeout seconds"),
    ] = 120.0,
    limit: Annotated[
        int,
        typer.Option("--limit", help="Page size when listing invocations (1–100)"),
    ] = 50,
    cursor: Annotated[
        Optional[str],
        typer.Option("--cursor", help="Opaque cursor from a previous list page"),
    ] = None,
    status_filter: Annotated[
        Optional[str],
        typer.Option("--status", help="Filter by invocation status"),
    ] = None,
    trigger: Annotated[
        Optional[str],
        typer.Option("--trigger", help="Filter by trigger_type"),
    ] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "table",
) -> None:
    """List recent invocations, show one invocation's logs, or --follow live SSE."""
    try:
        client = _client(profile)
        if invocation_id and follow:
            console = _rich_console()
            for event in client.functions.stream_logs(
                name, invocation_id, timeout_seconds=timeout
            ):
                typ = str(event.get("type") or "")
                if typ == "status":
                    console.print(f"[dim]status[/dim] {event.get('status')}")
                elif typ == "log":
                    console.print(str(event.get("line") or ""))
                elif typ == "logs":
                    text_logs = str(event.get("logs") or "")
                    if text_logs.strip():
                        console.print(text_logs)
                elif typ == "error":
                    console.print(f"[red]{event.get('message') or event}[/red]")
                elif typ in {"end", "done"}:
                    st = event.get("status")
                    console.print(f"[green]✓[/green] {st or 'done'}")
                    return
                elif typ == "timeout":
                    console.print("[yellow]stream timeout[/yellow]")
                    raise SystemExit(1)
            return
        if invocation_id:
            detail = client.functions.get_invocation(name, invocation_id)
            if output == "table":
                console = _rich_console()
                console.print(
                    f"[bold]{detail.get('status')}[/bold]  "
                    f"trigger={detail.get('trigger_type')}  "
                    f"duration={detail.get('duration_ms')}ms"
                )
                if detail.get("error_message"):
                    console.print(f"[red]{detail['error_message']}[/red]")
                logs = detail.get("logs") or ""
                console.print(logs if str(logs).strip() else "(no logs)")
                return
            emit(detail, output_format=_output_option(output))
            return
        page = client.functions.logs(
            name,
            limit=limit,
            cursor=cursor,
            status=status_filter,
            trigger=trigger,
        )
        items = page.get("items", []) if isinstance(page, dict) else page
        emit(
            items,
            output_format=_output_option(output),
            columns=["id", "status", "trigger_type", "duration_ms", "created_at"],
        )
        if isinstance(page, dict) and page.get("next_cursor") and output == "table":
            _rich_console().print(f"[dim]next_cursor={page['next_cursor']}[/dim]")
    except HomeCloudError as exc:
        _handle_error(exc)


@fn_app.command("watch")
def fn_watch(
    name: Annotated[str, typer.Argument(help="Function name")],
    wait: Annotated[
        int,
        typer.Option(
            "--wait",
            "-w",
            help="Seconds to wait for a new invocation before exit (0 = forever)",
        ),
    ] = 120,
    poll: Annotated[
        float,
        typer.Option("--poll", help="Seconds between polls for a new invocation id"),
    ] = 2.0,
    since_id: Annotated[
        Optional[str],
        typer.Option("--since-id", help="Only report invocations newer than this id"),
    ] = None,
    follow_timeout: Annotated[
        float,
        typer.Option("--follow-timeout", help="SSE timeout once an invocation id is known"),
    ] = 120.0,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Wait for the next function invocation and stream its logs live (SSE)."""
    import time

    try:
        client = _client(profile)
        console = _rich_console()
        page = client.functions.logs(name, limit=50)
        items = page.get("items", []) if isinstance(page, dict) else page
        known = {str(i.get("id")) for i in items}
        if since_id:
            known.add(str(since_id))
        deadline = None if wait <= 0 else time.monotonic() + wait
        console.print(
            f"Watching [bold]{name}[/bold] "
            f"(wait={'forever' if wait <= 0 else f'{wait}s'}, poll={poll}s)…"
        )
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                console.print(
                    f"[yellow]No new invocation for {name} within {wait}s — exiting.[/yellow]"
                )
                raise SystemExit(1)
            time.sleep(max(0.5, poll))
            latest_page = client.functions.logs(name, limit=50)
            latest = (
                latest_page.get("items", [])
                if isinstance(latest_page, dict)
                else latest_page
            )
            for item in latest:
                iid = str(item.get("id") or "")
                if not iid or iid in known:
                    continue
                known.add(iid)
                status = str(item.get("status") or "")
                console.print(f"[bold]invocation[/bold] {iid}  status={status}")
                for event in client.functions.stream_logs(
                    name, iid, timeout_seconds=follow_timeout
                ):
                    typ = str(event.get("type") or "")
                    if typ == "status":
                        console.print(f"[dim]status[/dim] {event.get('status')}")
                    elif typ == "log":
                        console.print(str(event.get("line") or ""))
                    elif typ == "logs":
                        text_logs = str(event.get("logs") or "")
                        if text_logs.strip():
                            console.print(text_logs)
                    elif typ == "error":
                        console.print(f"[red]{event.get('message') or event}[/red]")
                    elif typ in {"end", "done"}:
                        console.print(f"[green]✓[/green] {event.get('status') or 'done'}")
                        break
                    elif typ == "timeout":
                        console.print("[yellow]stream timeout[/yellow]")
                        break
                return
    except HomeCloudError as exc:
        _handle_error(exc)


def _normalize_registry_host(host: str) -> str:
    h = (host or "").strip()
    for prefix in ("https://", "http://"):
        if h.startswith(prefix):
            h = h[len(prefix) :]
    return h.rstrip("/")


def _ir_registry_host(client: HomeCloudClient, override: str | None = None) -> str:
    if override:
        return _normalize_registry_host(override)
    host: str | None = None
    if client._ctx.has_console_session:
        try:
            data = client.ir.list()
            raw = data.get("registry_host")
            if isinstance(raw, str) and raw.strip():
                host = raw
        except HomeCloudError:
            pass
    if not host:
        apex = (client._ctx.profile.apex or "holab.abrdns.com").strip().rstrip("/")
        host = f"ir.{apex}"
    return _normalize_registry_host(host)


@ir_app.command("get-login-password")
def ir_get_login_password(
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
) -> None:
    """Print Access Key secret for ``docker login --password-stdin`` (AWS ECR-style)."""
    client = _client(profile)
    try:
        client._ctx.require_access_key()
    except HomeCloudError as exc:
        _handle_error(exc)
    secret = client._ctx.profile.secret_access_key or ""
    # stdout only — suitable for piping; no trailing status text
    typer.echo(secret)


@ir_app.command("login")
def ir_login(
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    registry: Annotated[
        Optional[str],
        typer.Option("--registry", help="Registry host override (default: ir.{apex})"),
    ] = None,
    print_only: Annotated[
        bool,
        typer.Option(
            "--print-only",
            help="Print pipe instructions only; do not run docker login",
        ),
    ] = False,
) -> None:
    """Log Docker into Image Registry (IR) using the configured Access Key profile."""
    client = _client(profile)
    try:
        client._ctx.require_access_key()
    except HomeCloudError as exc:
        _handle_error(exc)
    access_key_id = client._ctx.profile.access_key_id or ""
    secret = client._ctx.profile.secret_access_key or ""
    host = _ir_registry_host(client, registry)

    pipe_cmd = (
        f"homecloud ir get-login-password | docker login --username {access_key_id} "
        f"--password-stdin {host}"
    )
    if print_only:
        typer.echo(pipe_cmd)
        typer.echo(f"# Username is Access Key id; password from profile ({client._ctx.profile_name})")
        typer.echo(f"# Push: docker push {host}/{{account_number}}/{{repo}}:tag")
        return

    docker_bin = shutil.which("docker")
    if not docker_bin:
        typer.echo("docker not found on PATH. Install Docker Desktop / CLI, or run:", err=True)
        typer.echo(f"  {pipe_cmd}", err=True)
        raise SystemExit(1)

    try:
        proc = subprocess.run(
            [
                docker_bin,
                "login",
                host,
                "--username",
                access_key_id,
                "--password-stdin",
            ],
            input=secret,
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        typer.echo(f"Failed to run docker login: {exc}", err=True)
        typer.echo(f"  {pipe_cmd}", err=True)
        raise SystemExit(1) from exc

    if proc.stdout.strip():
        typer.echo(proc.stdout.strip())
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "docker login failed").strip()
        typer.echo(err, err=True)
        raise SystemExit(proc.returncode or 1)
    if not (proc.stdout or "").strip():
        typer.echo(f"Login Succeeded ({host})")


@ir_app.command("repo")
def ir_repo(
    action: Annotated[str, typer.Argument(help="list | create | get | delete")],
    name: Annotated[Optional[str], typer.Argument()] = None,
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="json|table|yaml")] = "table",
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Do not prompt for confirmation (delete)"),
    ] = False,
) -> None:
    """Manage IR repositories (Access Key SigV1 or console JWT)."""
    if action not in {"list", "create", "get", "delete"}:
        raise typer.BadParameter("action must be list, create, get, or delete")
    if action != "list" and not name:
        raise typer.BadParameter(f"name required for {action}")
    if action == "delete":
        _confirm_destructive(f"Delete IR repository {name!r} and all its images?", yes)
    client = _client(profile)
    try:
        if action == "list":
            data = client.ir.list()
            emit(data.get("items", data), output_format=_output_option(output), columns=["name", "status", "zot_namespace"])
            return
        if action == "create":
            data = client.ir.create(name)
            emit(data, output_format=_output_option(output))
            return
        if action == "get":
            emit(client.ir.get(name), output_format=_output_option(output))
            return
        client.ir.delete(name)
        typer.echo(f"Deleted repository {name}")
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)


@ir_app.command("usage")
def ir_usage(
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="json|table|yaml")] = "table",
) -> None:
    """Show IR quota usage."""
    client = _client(profile)
    emit(client.ir.usage(), output_format=_output_option(output))


ir_tags_app = typer.Typer(help="Image tags in an IR repository")
ir_lifecycle_app = typer.Typer(help="Repository lifecycle (retention) policy")
ir_app.add_typer(ir_tags_app, name="tags")
ir_app.add_typer(ir_lifecycle_app, name="lifecycle")


@ir_tags_app.command("list")
def ir_tags_list(
    repo: Annotated[str, typer.Argument(help="Repository name")],
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List pushed tags and digests (requires resources.read)."""
    try:
        data = _client(profile).ir.list_tags(repo)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(
        data.get("items", data) if isinstance(data, dict) else data,
        output_format=_output_option(output),
        columns=["tag", "digest", "size_bytes", "image_ref"],
    )


@ir_lifecycle_app.command("get")
def ir_lifecycle_get(
    repo: Annotated[str, typer.Argument(help="Repository name")],
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="json|table|yaml")] = "json",
) -> None:
    """Show keep_last / protected_tags for a repository."""
    try:
        data = _client(profile).ir.get_lifecycle(repo)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(data, output_format=_output_option(output))


@ir_lifecycle_app.command("put")
def ir_lifecycle_put(
    repo: Annotated[str, typer.Argument(help="Repository name")],
    keep_last: Annotated[
        Optional[int],
        typer.Option("--keep-last", min=0, max=10_000, help="Keep the newest N tags (0 = unlimited)"),
    ] = None,
    protect_tag: Annotated[
        Optional[list[str]],
        typer.Option("--protect-tag", help="Tag never pruned (repeatable)"),
    ] = None,
    clear_protected: Annotated[
        bool,
        typer.Option("--clear-protected", help="Remove all protected tags"),
    ] = False,
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="json|table|yaml")] = "json",
) -> None:
    """Update lifecycle policy (requires resources.update)."""
    try:
        if protect_tag and clear_protected:
            raise HomeCloudError("pass either --protect-tag or --clear-protected, not both")
        protected: list[str] | None = [] if clear_protected else (list(protect_tag) if protect_tag else None)
        if keep_last is None and protected is None:
            raise HomeCloudError("pass --keep-last, --protect-tag, and/or --clear-protected")
        data = _client(profile).ir.put_lifecycle(repo, keep_last=keep_last, protected_tags=protected)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(data, output_format=_output_option(output))


@mail_app.command("mailboxes")
def mail_mailboxes(
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "table",
) -> None:
    """List mailboxes (Access Key with mail:* or console login)."""
    try:
        items = _client(profile).mail.list_mailboxes()
        emit(
            items,
            output_format=_output_option(output),
            columns=["email", "status", "unread_count", "display_name", "id"],
        )
    except HomeCloudError as exc:
        _handle_error(exc)


@mail_app.command("messages")
def mail_messages(
    mailbox_id: Annotated[Optional[str], typer.Option("--mailbox-id")] = None,
    folder: Annotated[Optional[str], typer.Option("--folder")] = None,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "table",
) -> None:
    """List message metadata (requires console login)."""
    try:
        data = _client(profile).mail.list_messages(
            mailbox_id=mailbox_id,
            folder=folder,
            limit=limit,
        )
        emit(
            data.get("items", []),
            output_format=_output_option(output),
            columns=["id", "subject", "from_address", "direction", "has_attachments", "created_at"],
        )
    except HomeCloudError as exc:
        _handle_error(exc)


@mail_app.command("get")
def mail_get(
    message_id: Annotated[str, typer.Argument(help="Message id")],
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Fetch full message including HTML body and attachment metadata."""
    try:
        detail = _client(profile).mail.get_message(message_id)
        emit(detail, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@mail_app.command("attachment")
def mail_attachment(
    message_id: Annotated[str, typer.Argument(help="Message id")],
    part_id: Annotated[str, typer.Argument(help="Attachment part id")],
    dest: Annotated[Path, typer.Option("--dest", "-d", help="Output file path")],
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
) -> None:
    """Download one attachment to a local file."""
    try:
        raw = _client(profile).mail.download_attachment(message_id, part_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        typer.echo(f"Wrote {len(raw)} bytes to {dest}")
    except HomeCloudError as exc:
        _handle_error(exc)


@usage_app.command("list")
def usage_list(
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
    group_by: Annotated[str, typer.Option("--group-by")] = "metric",
) -> None:
    """Show metered usage quantities (no prices)."""
    try:
        data = _client(profile).usage.list(group_by=group_by)
        emit(data, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@billing_app.command("summary")
def billing_summary(
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Month-to-date estimate (USD)."""
    try:
        emit(_client(profile).billing.summary(), output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@billing_app.command("forecast")
def billing_forecast(
    horizon: Annotated[int, typer.Option("--horizon")] = 30,
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Period forecast (Estimate)."""
    try:
        emit(_client(profile).billing.forecast(horizon), output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@billing_app.command("invoices")
def billing_invoices(
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "table",
) -> None:
    """List invoices."""
    try:
        items = _client(profile).billing.invoices()
        emit(items, output_format=_output_option(output), columns=["number", "period", "status", "total_cents"])
    except HomeCloudError as exc:
        _handle_error(exc)


@monitoring_app.command("workspace")
def monitoring_workspace(
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Show the account Monitoring workspace."""
    try:
        emit(_client(profile).monitoring.workspace(), output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@monitoring_app.command("dashboards")
def monitoring_dashboards(
    profile: Annotated[Optional[str], typer.Option("--profile", "-p")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "table",
) -> None:
    """List default Monitoring dashboards."""
    try:
        items = _client(profile).monitoring.dashboards()
        emit(items, output_format=_output_option(output), columns=["id", "title", "metric"])
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("list")
def domains_list(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List custom domains."""
    try:
        items = _client(profile).domains.list()
        emit(
            items,
            output_format=_output_option(output),
            columns=["name", "fqdn", "dns_mode", "status", "verified"],
        )
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("create")
def domains_create(
    hostname: Annotated[str, typer.Argument(help="FQDN to add")],
    dns_mode: Annotated[str, typer.Option("--dns-mode", help="external or homecloud")] = "external",
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Create a domain (External DNS or HomeCloud hosted zone)."""
    try:
        result = _client(profile).domains.create(hostname, dns_mode=dns_mode)
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("get")
def domains_get(
    ref: Annotated[str, typer.Argument(help="Domain id or hostname")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Show a domain."""
    try:
        emit(_client(profile).domains.get(ref), output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("verify")
def domains_verify(
    domain_id: Annotated[str, typer.Argument(help="Domain id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Verify TXT or nameserver delegation."""
    try:
        emit(_client(profile).domains.verify(domain_id), output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("delete")
def domains_delete(
    ref: Annotated[str, typer.Argument(help="Domain id or hostname")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Delete a domain (detach services first)."""
    try:
        _client(profile).domains.delete(ref)
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("records")
def domains_records(
    domain_id: Annotated[str, typer.Argument(help="Domain id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "table",
) -> None:
    """List DNS records on a HomeCloud hosted zone."""
    try:
        items = _client(profile).domains.list_records(domain_id)
        emit(items, output_format=_output_option(output), columns=["host", "type", "record", "ttl", "origin", "mode"])
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("record-create")
def domains_record_create(
    domain_id: Annotated[str, typer.Argument(help="Domain id")],
    record_type: Annotated[str, typer.Option("--type", help="A, AAAA, CNAME, TXT, MX, CAA, SRV")],
    record: Annotated[str, typer.Option("--record", help="Rdata")],
    host: Annotated[str, typer.Option("--host", help="Relative host (empty = apex)")] = "",
    ttl: Annotated[int, typer.Option("--ttl")] = 300,
    priority: Annotated[Optional[int], typer.Option("--priority")] = None,
    mode: Annotated[Optional[str], typer.Option("--mode", help="static or dynamic (A/AAAA)")] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Create a DNS record on a hosted zone."""
    try:
        result = _client(profile).domains.create_record(
            domain_id,
            record_type=record_type,
            record=record,
            host=host,
            ttl=ttl,
            priority=priority,
            mode=mode,
        )
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("record-update")
def domains_record_update(
    domain_id: Annotated[str, typer.Argument(help="Domain id")],
    record_id: Annotated[str, typer.Argument(help="Record id")],
    record_type: Annotated[str, typer.Option("--type", help="A, AAAA, CNAME, TXT, MX, CAA, SRV")],
    record: Annotated[str, typer.Option("--record", help="Rdata")],
    host: Annotated[str, typer.Option("--host", help="Relative host (empty = apex)")] = "",
    ttl: Annotated[int, typer.Option("--ttl")] = 300,
    priority: Annotated[Optional[int], typer.Option("--priority")] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Update a user-origin DNS record on a hosted zone."""
    try:
        result = _client(profile).domains.update_record(
            domain_id,
            record_id,
            record_type=record_type,
            record=record,
            host=host,
            ttl=ttl,
            priority=priority,
        )
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("record-delete")
def domains_record_delete(
    domain_id: Annotated[str, typer.Argument(help="Domain id")],
    record_id: Annotated[str, typer.Argument(help="Record id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Delete a user-origin DNS record on a hosted zone."""
    try:
        _client(profile).domains.delete_record(domain_id, record_id)
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("attach")
def domains_attach(
    domain_id: Annotated[str, typer.Argument(help="Domain id")],
    target_id: Annotated[str, typer.Option("--target-id", help="Application, function, or bucket id")],
    target_type: Annotated[str, typer.Option("--target-type")] = "application",
    host: Annotated[str, typer.Option("--host", help="Relative host (empty = apex)")] = "",
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Attach a hostname to a service."""
    try:
        result = _client(profile).domains.attach(
            domain_id, target_id=target_id, target_type=target_type, host=host
        )
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@domains_app.command("detach")
def domains_detach(
    attachment_id: Annotated[str, typer.Argument(help="Attachment id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Detach a hostname from a service."""
    try:
        _client(profile).domains.detach(attachment_id)
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("list")
def containers_list(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List container services (console JWT → compute)."""
    try:
        items = _client(profile).containers.list_services()
        emit(
            items,
            output_format=_output_option(output),
            columns=["name", "status", "region_code", "desired_count", "generation"],
        )
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("create")
def containers_create(
    name: Annotated[str, typer.Argument(help="Service name")],
    image: Annotated[str, typer.Option("--image", help="Image ref (tag or digest)")],
    region: Annotated[str, typer.Option("--region", help="Region code")] = "eu-central",
    cpu_milli: Annotated[int, typer.Option("--cpu-milli", help="CPU millicores")] = 250,
    memory_mib: Annotated[int, typer.Option("--memory-mib", help="Memory MiB")] = 512,
    port: Annotated[Optional[int], typer.Option("--port", help="Container port")] = 80,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Create a container service (202 + Operation)."""
    try:
        result = _client(profile).containers.create_service(
            name=name,
            region_code=region,
            image=image,
            cpu_milli=cpu_milli,
            memory_mib=memory_mib,
            port=port,
        )
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("get")
def containers_get(
    service_id: Annotated[str, typer.Argument(help="Service id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Get a container service."""
    try:
        result = _client(profile).containers.get_service(service_id)
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("delete")
def containers_delete(
    service_id: Annotated[str, typer.Argument(help="Service id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Delete a container service (202 + Operation)."""
    try:
        result = _client(profile).containers.delete_service(service_id)
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("scale")
def containers_scale(
    service_id: Annotated[str, typer.Argument(help="Service id")],
    count: Annotated[int, typer.Argument(help="Desired task count")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Scale desired task count (no new Revision)."""
    try:
        result = _client(profile).containers.update_service(service_id, desired_count=count)
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("force-redeploy")
def containers_force_redeploy(
    service_id: Annotated[str, typer.Argument(help="Service id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Force redeploy — same Revision, new rollout."""
    try:
        result = _client(profile).containers.force_redeploy(service_id)
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("rollback")
def containers_rollback(
    service_id: Annotated[str, typer.Argument(help="Service id")],
    revision_id: Annotated[str, typer.Argument(help="Target revision id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Rollback Service to a prior Revision."""
    try:
        result = _client(profile).containers.rollback(service_id, revision_id)
        emit(result, output_format=_output_option(output))
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("deployments")
def containers_deployments(
    service_id: Annotated[str, typer.Argument(help="Service id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List deployments (rollouts) for a service."""
    try:
        items = _client(profile).containers.list_deployments(service_id)
        emit(
            items,
            output_format=_output_option(output),
            columns=["id", "kind", "status", "healthy_count", "desired_count", "failure_code"],
        )
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("tasks")
def containers_tasks(
    service_id: Annotated[str, typer.Argument(help="Service id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List tasks for a service."""
    try:
        items = _client(profile).containers.list_tasks(service_id)
        emit(
            items,
            output_format=_output_option(output),
            columns=["id", "observed_state", "healthy", "desired_state", "failure_code"],
        )
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("revisions")
def containers_revisions(
    service_id: Annotated[str, typer.Argument(help="Service id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List revisions for a service."""
    try:
        items = _client(profile).containers.list_revisions(service_id)
        emit(
            items,
            output_format=_output_option(output),
            columns=["revision_number", "image_digest", "cpu_milli", "memory_mib"],
        )
    except HomeCloudError as exc:
        _handle_error(exc)


@containers_app.command("logs")
def containers_logs(
    task_id: Annotated[str, typer.Argument(help="Task id")],
    limit: Annotated[int, typer.Option("--limit", help="Max log lines")] = 200,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """Show retained logs for a task."""
    try:
        items = _client(profile).containers.task_logs(task_id, limit=limit)
        emit(
            items,
            output_format=_output_option(output),
            columns=["ts", "stream", "line"],
        )
    except HomeCloudError as exc:
        _handle_error(exc)


@diagrams_app.command("list")
def diagrams_list(
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List diagrams (requires diagrams.read)."""
    try:
        items = _client(profile).diagrams.list()
        emit(
            items,
            output_format=_output_option(output),
            columns=["id", "name", "revision", "node_count", "edge_count"],
        )
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)


@diagrams_app.command("get")
def diagrams_get(
    diagram_id: Annotated[str, typer.Argument(help="Diagram id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Show a diagram including its document."""
    try:
        emit(_client(profile).diagrams.get(diagram_id), output_format=_output_option(output))
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)


@diagrams_app.command("create")
def diagrams_create(
    name: Annotated[str, typer.Argument(help="Diagram name")],
    description: Annotated[Optional[str], typer.Option("--description", "-d")] = None,
    document_file: Annotated[
        Optional[Path],
        typer.Option(
            "--document-file",
            help="JSON document file (nodes/edges)",
            exists=True,
            readable=True,
        ),
    ] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Create a diagram (requires diagrams.create)."""
    try:
        document: dict[str, Any] | None = None
        if document_file is not None:
            document = json.loads(document_file.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise HomeCloudError("--document-file must contain a JSON object")
        result = _client(profile).diagrams.create(
            name, description=description, document=document
        )
        emit(result, output_format=_output_option(output))
    except json.JSONDecodeError as exc:
        _handle_error(HomeCloudError(f"invalid JSON in --document-file: {exc}"))
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)


@diagrams_app.command("patch")
def diagrams_patch(
    diagram_id: Annotated[str, typer.Argument(help="Diagram id")],
    name: Annotated[Optional[str], typer.Option("--name")] = None,
    description: Annotated[Optional[str], typer.Option("--description", "-d")] = None,
    document_file: Annotated[
        Optional[Path],
        typer.Option(
            "--document-file",
            help="JSON document file (nodes/edges)",
            exists=True,
            readable=True,
        ),
    ] = None,
    revision: Annotated[
        Optional[int],
        typer.Option("--revision", help="Expected revision for optimistic lock"),
    ] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Update a diagram (requires diagrams.update)."""
    try:
        document: dict[str, Any] | None = None
        if document_file is not None:
            document = json.loads(document_file.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise HomeCloudError("--document-file must contain a JSON object")
        if name is None and description is None and document is None:
            raise HomeCloudError("pass --name, --description, and/or --document-file")
        result = _client(profile).diagrams.update(
            diagram_id,
            name=name,
            description=description,
            document=document,
            revision=revision,
        )
        emit(result, output_format=_output_option(output))
    except json.JSONDecodeError as exc:
        _handle_error(HomeCloudError(f"invalid JSON in --document-file: {exc}"))
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)


@diagrams_app.command("delete")
def diagrams_delete(
    diagram_id: Annotated[str, typer.Argument(help="Diagram id")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not prompt for confirmation")] = False,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Delete a diagram (requires diagrams.delete)."""
    _confirm_destructive(f"Delete diagram {diagram_id!r}? This cannot be undone.", yes)
    try:
        _client(profile).diagrams.delete(diagram_id)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    typer.echo(f"Deleted diagram {diagram_id}")


diagrams_shares_app = typer.Typer(help="Public share links for a diagram")
diagrams_app.add_typer(diagrams_shares_app, name="shares")


@diagrams_shares_app.command("list")
def diagrams_shares_list(
    diagram_id: Annotated[str, typer.Argument(help="Diagram id")],
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o", help="table|json|yaml")] = "table",
) -> None:
    """List share links (requires diagrams.read)."""
    try:
        items = _client(profile).diagrams.list_shares(diagram_id)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(
        items,
        output_format=_output_option(output),
        columns=["id", "label", "expires_at", "revoked_at", "created_at"],
    )


@diagrams_shares_app.command("create")
def diagrams_shares_create(
    diagram_id: Annotated[str, typer.Argument(help="Diagram id")],
    expires_in: Annotated[
        str,
        typer.Option("--expires-in", help="never | 7d | 30d"),
    ] = "never",
    label: Annotated[Optional[str], typer.Option("--label", help="Optional label")] = None,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
    output: Annotated[str, typer.Option("--output", "-o")] = "json",
) -> None:
    """Create a public share link (requires diagrams.update)."""
    try:
        if expires_in not in {"never", "7d", "30d"}:
            raise HomeCloudError("--expires-in must be never, 7d, or 30d")
        result = _client(profile).diagrams.create_share(
            diagram_id, expires_in=expires_in, label=label
        )
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    emit(result, output_format=_output_option(output))


@diagrams_shares_app.command("revoke")
def diagrams_shares_revoke(
    diagram_id: Annotated[str, typer.Argument(help="Diagram id")],
    share_id: Annotated[str, typer.Argument(help="Share id")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not prompt for confirmation")] = False,
    profile: Annotated[Optional[str], typer.Option(help="Profile name")] = None,
) -> None:
    """Revoke a share link (requires diagrams.update)."""
    _confirm_destructive(f"Revoke share {share_id!r}? The public link stops working.", yes)
    try:
        _client(profile).diagrams.revoke_share(diagram_id, share_id)
    except (HomeCloudError, FileNotFoundError, ValueError) as exc:
        _handle_error(exc)
    typer.echo(f"Revoked share {share_id}")


def _ensure_utf8_stdio() -> None:
    """Force UTF-8 on stdout/stderr so Windows redirects do not crash on →/✓/Hebrew."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main() -> None:
    """CLI entrypoint — catch every failure so users never see a Python traceback."""
    try:
        _ensure_utf8_stdio()
        from homecloud_cli.bootstrap import maybe_self_install

        if maybe_self_install():
            return
        # standalone_mode=False: Click/Typer re-raise instead of printing their own
        # stacks; we format everything in ``_exit_with_error``.
        #
        # In this mode Click *returns* the exit code of ``typer.Exit(code=N)``
        # (raised by ``_handle_error``) instead of calling ``sys.exit``. Propagate it,
        # otherwise every handled failure would end the process with status 0.
        rv = app(standalone_mode=False)
        if isinstance(rv, int) and not isinstance(rv, bool) and rv != 0:
            raise SystemExit(rv)
    except GeneratorExit:
        raise
    except BaseException as exc:
        _exit_with_error(exc)
