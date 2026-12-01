# homecloud-cli

Thin command-line wrapper over [`homecloud-sdk`](https://github.com/HomeCloudLab/homecloud-sdk),
distributed as a **single binary** (no Python required for end users).

## End users — install

**Linux / macOS:**

```bash
curl -fsSL https://homecloud-cli.so.holab.abrdns.com/install/install.sh | bash
```

**Windows (PowerShell):**

```powershell
irm https://homecloud-cli.so.holab.abrdns.com/install/install.ps1 | iex
```

**Windows (double-click):** download `homecloud-windows-amd64.exe` and open it from Explorer — it installs to `%LOCALAPPDATA%\Programs\HomeCloud` and updates User PATH. Then open a new terminal and run `homecloud configure` or `homecloud login`.

Direct binary URLs: [docs/DISTRIBUTION.md](docs/DISTRIBUTION.md)

```bash
homecloud version
homecloud configure
homecloud login
homecloud login --browser   # passkeys / security keys
homecloud apps list
homecloud me whoami
homecloud me permissions
homecloud access-keys list
homecloud iam policies list
homecloud users list
homecloud mq send orders --body '{"id": 1}'
homecloud so ls my-bucket
```

### Credential precedence

Highest wins: `--access-key-id/--secret-access-key` flags > explicit profile (`--profile`, `HOMECLOUD_PROFILE`/`HC_PROFILE`) > env access keys (`HOMECLOUD_ACCESS_KEY_ID`/`HOMECLOUD_SECRET_ACCESS_KEY`, `HC_*`) > default profile in `~/.homecloud/credentials`.
Env keys never override `--profile`; a missing explicit profile is an error. `homecloud config show` prints `credential_source`.
`homecloud configure` only makes the profile the default when none exists or with `--set-default`.

### Identity & access commands

`homecloud me` (`whoami`, `permissions`, `context`, `mfa`, `devices list|revoke`, `update`), `access-keys` (`list|create|delete|rotate`), `iam` (`policies|roles|groups|service-accounts|attachments|simulate|permissions|registry`), `users` (`list|create|update|delete`, `members list|invite|update|remove`). Destructive commands need `--yes`; a 403 prints the missing permission. `me update|mfa|devices` need a console login (`homecloud login`). Full reference: `homecloud-docs/docs/en/cli/commands/identity.md`.

See [docs/DISTRIBUTION.md](docs/DISTRIBUTION.md) for release pipeline and [docs/SMOKE_TEST.md](docs/SMOKE_TEST.md) for E2E verification.

## Developers — source install

This repo contains **only** `homecloud_cli` (Typer / Rich UI). Auth, HTTP, signing,
and SO/MQ live in the separate `homecloud-sdk` package.

```bash
# From a checkout that has both repos as siblings:
#   .../homecloud-sdk
#   .../homecloud-cli
pip install -e ../homecloud-sdk -e ".[dev]"
pytest tests/ -q
```

After PyPI publish:

```bash
pip install -e ".[dev]"   # pulls homecloud-sdk from PyPI
```

## Build standalone binary

PyInstaller bundles the installed `homecloud-sdk` + this CLI into one executable:

```bash
pip install -e ../homecloud-sdk -e ".[build]"
./scripts/build-binary.sh    # Linux/macOS
# or
.\scripts\build-binary.ps1  # Windows
```

## What CLI does NOT contain

HTTP, auth, signing, account resolution, or endpoint routing — all in `homecloud-sdk`.
