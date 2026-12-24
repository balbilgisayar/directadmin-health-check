# directadmin-health-check

Read-only health checks for Linux servers running DirectAdmin or any multi-site hosting stack.
One command, made for cron, that answers three questions:

- **SSL** – is any certificate expired, about to expire, or not trusted?
- **Disk** – is any mount point running out of space or inodes?
- **Backups** – is the latest backup recent enough and not suspiciously small?

Python 3.9+ standard library only. No pip dependencies, no agent, no database.

```text
STATUS    CHECK   TARGET         MESSAGE
--------  ------  -------------  -------
OK        ssl     example.com    expires in 62 days (2030-03-04)
WARNING   ssl     example.org    expires in 9 days (2030-01-10)
OK        disk    /              space 41.3% used, 58.2 GiB free; inodes 12.0% used
CRITICAL  backup  admin-backups  latest is 51.4h old, 812.6 MiB (older than 26h)

server.example.com: CRITICAL (2 ok, 1 warning, 1 critical)
```

## Quick start

```bash
git clone https://github.com/balbilgisayar/directadmin-health-check.git
cd directadmin-health-check
cp config.example.json config.json   # then edit it
python3 -m directadmin_health_check
```

Or run `pip install .` to get a `directadmin-health-check` command.

On distributions whose default `python3` is older than 3.9 (such as AlmaLinux 8), install a newer
one alongside it and use e.g. `python3.9` instead.

## Usage

```bash
python3 -m directadmin_health_check -c /path/to/config.json   # table
python3 -m directadmin_health_check --json                    # JSON report
python3 -m directadmin_health_check --only ssl --only disk    # selected checks
python3 -m directadmin_health_check --quiet --notify          # cron mode
```

| Option | Meaning |
| --- | --- |
| `-c`, `--config FILE` | Config file (default `./config.json`) |
| `--only TYPE` | Run only `ssl`, `disk` or `backup`; repeatable |
| `--json` | Print the report as JSON |
| `-q`, `--quiet` | Print nothing when everything is OK |
| `--notify` | Send the configured webhook/email notifications |
| `--env-file FILE` | Notification settings (default: `.env` next to the config file) |
| `--version` | Print the version |

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | All checks OK |
| `1` | At least one warning |
| `2` | At least one critical |
| `3` | Invalid usage or configuration, or checks were OK but a notification failed |

## Configuration

See [`config.example.json`](config.example.json). Every section is optional, but at least one check
must be configured. Settings at section level apply to every entry, and any entry can override them
by being an object instead of a string. Unknown keys are rejected so typos cannot silently disable a
check; keys starting with `_` are ignored and can hold comments.

**`ssl`** – entries in `domains` are `"host"`, `"host:port"` or an object with `host`.

| Key | Default | Meaning |
| --- | --- | --- |
| `warning_days` / `critical_days` | `14` / `3` | Alert when fewer days than this remain |
| `timeout_seconds` | `10` | Network timeout |
| `port` | `443` | TLS port (implicit TLS, not STARTTLS) |
| `verify` | `true` | Untrusted or mismatched certificates are critical; `false` checks the expiry date only |
| `address` | – | Per entry: connect to this IP/host but request `host`, e.g. an origin behind a CDN |

**`disk`** – entries in `mounts` are paths or an object with `path`.

| Key | Default | Meaning |
| --- | --- | --- |
| `warning_percent` / `critical_percent` | `80` / `90` | Space used, calculated like `df` |
| `inode_warning_percent` / `inode_critical_percent` | `80` / `90` | Inodes used |
| `require_mount` | `false` | Critical if the path is not a mount point, e.g. an unmounted backup disk |

**`backups`** – entries in `directories` are paths or an object with `path` and an optional `name`.
Only the most recently modified matching file is evaluated; a violation is critical.

| Key | Default | Meaning |
| --- | --- | --- |
| `max_age_hours` | `26` | Maximum age of the latest file |
| `min_size_mb` | `1` | Minimum size of the latest file, in MiB |
| `patterns` | `["*"]` | File name patterns, case-sensitive |
| `recursive` | `false` | Also search subdirectories |

If one directory holds a separate archive per user, the newest file only proves that *some* backup
succeeded. Add one entry per user with a specific pattern to check each of them.

## Cron

Run as a user that can read the backup directories; root is not otherwise needed.

```cron
# Every hour: cron mails the output only when something is wrong
17 * * * * cd /path/to/directadmin-health-check && timeout 300 python3 -m directadmin_health_check --quiet

# Every day: send webhook/email notifications instead
43 7 * * * cd /path/to/directadmin-health-check && timeout 300 python3 -m directadmin_health_check --quiet --notify >/dev/null
```

The tool keeps no state, so an ongoing problem is reported on every run. Choose the schedule to
match how often you want to be reminded.

## Notifications

```bash
cp .env.example .env
chmod 600 .env
```

Fill in a webhook, an email account, or both, and run with `--notify`. All settings are documented
in [`.env.example`](.env.example). Nothing is ever sent without `--notify`.

`DAHC_WEBHOOK_FORMAT` selects the payload: `json` (the full report below), `slack` (also accepted by
Mattermost) or `discord`. Redirects are not followed. Reports contain your hostname, domains and
paths, so send them only to endpoints you trust.

## JSON output

`--json` writes one object to stdout. Errors go to stderr, so on exit code `3` caused by bad
configuration stdout is empty. With `--quiet`, stdout is also empty when everything is OK.

```json
{
  "schema_version": 1,
  "tool_version": "1.0.0",
  "hostname": "server.example.com",
  "generated_at": "2030-01-01T06:17:03Z",
  "status": "warning",
  "exit_code": 1,
  "summary": { "total": 1, "ok": 0, "warning": 1, "critical": 0 },
  "checks": [
    {
      "type": "ssl",
      "target": "example.org",
      "status": "warning",
      "message": "expires in 9 days (2030-01-10)",
      "details": {
        "host": "example.org",
        "port": 443,
        "address": null,
        "expires_at": "2030-01-10T12:00:00Z",
        "days_remaining": 9,
        "verified": true
      }
    }
  ]
}
```

| Field | Type | Notes |
| --- | --- | --- |
| `schema_version` | integer | Increased on incompatible changes |
| `status` | string | Worst check status: `ok`, `warning` or `critical` |
| `exit_code` | integer | Code for `status`: `0`, `1` or `2` |
| `checks[].type` | string | `ssl`, `disk` or `backup` |
| `checks[].message` | string | For humans; do not parse, use `details` |
| `checks[].details` | object | Depends on `type`, see below |

Values in `details` are `null` when they could not be determined. If a check fails with an internal
error, `details` is an empty object. Timestamps are UTC (ISO 8601).

- **ssl**: `host`, `port`, `address`, `expires_at`, `days_remaining` (rounded down, negative once expired), `verified`
- **disk**: `path`, `total_bytes`, `available_bytes`, `used_percent`, `inodes_total`, `inodes_available`, `inodes_used_percent`
- **backup**: `path`, `latest_file`, `modified_at`, `age_hours`, `size_bytes`, `files_matched`

List only the problems:

```bash
python3 -m directadmin_health_check --json | jq '.checks[] | select(.status != "ok")'
```

## What "read-only" means

The tool reads its own config and `.env`, asks the kernel for filesystem and file metadata, and
performs TLS handshakes. It never opens backup files, never writes, renames or deletes anything on
the server, runs no external commands, and does not talk to DirectAdmin itself. It does not renew
certificates or test whether a backup can be restored.

## Development

```bash
python3 -m unittest discover -s tests   # no dependencies needed
python3 -m pytest                       # if pytest is installed
```

The tests use temporary directories and mocked sockets, so they need no network access.

## License

[MIT](LICENSE)
