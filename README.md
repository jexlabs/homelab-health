# homelab-health

The inside-the-box health checks your Uptime Kuma, Gatus or Healthchecks can't do. One file, no agent, no hub.

It runs disk, memory, systemd, container, HTTP, backup-freshness, certificate, SMART and pending-reboot checks on the machine itself — the things an outside monitor can only guess at — and pushes the results to the tools you already use.

## Runs on

Linux with Python 3.8+: Ubuntu, Debian, Proxmox VE, Fedora, Arch, Raspberry Pi OS, TrueNAS SCALE. Machines checked over SSH must be Linux too. On systems without systemd (Alpine, Unraid) and on macOS or Windows it runs, but the checks that need Linux or systemd are **skipped and listed**; disk, http, files, certs and containers work.

## Works with

- **Uptime Kuma** — add a Push monitor and paste its URL into `push:`
- **ntfy** — push to your phone; only when things change (`send: changes`)
- **Healthchecks.io** (and self-hosted healthchecks) — same
- **Any webhook** — the full JSON report is POSTed
- **cron / systemd timers** — exit codes 0/1/2 drive your alarms
- **Gatus** — via the webhook, or by reading the exit code

Healthchecks and Kuma push monitors alarm when the pings **stop**, so a dead machine is noticed too: this tool only reports while it is alive.

## Quick start

```sh
git clone https://github.com/jexlabs/homelab-health
cd homelab-health
python3 homelab_health.py --version
python3 homelab_health.py                    # runs the default checks, no config
mkdir -p ~/.config
cp examples/config.example.yaml ~/.config/homelab-health.yaml
python3 homelab_health.py --config ~/.config/homelab-health.yaml
```

To have it on the command line as `homelab-health`: `sudo install -m 755 homelab_health.py /usr/local/bin/homelab-health`.

What runs when there is no config file: **disk, memory, failed systemd units and containers** — the default four. **When you pass a config file, only the sections it contains are checked**: a config with `disk:` and `memory:` does not touch systemd or containers. A section present but empty (`systemd:` with nothing under it) still runs that check, with defaults. YAML needs PyYAML; JSON needs nothing but Python.

## Sample output

A real run (`python3 homelab_health.py --config examples/config.example.json --no-color --no-push`):

```
═══ homelab-health report ═══
  [✔ PASS] disk:/: /: 70.0% used (622750MB/936737MB)
  [⚠ WARN] memory: Memory: 77.5% used (6852MB free / 30475MB total)
  [✔ PASS] reboot: no restart pending (or not detectable on this system)
Summary: 2 PASS, 1 WARN
```

A check that cannot run on the system adds no line — instead one extra line names it:

```
Skipped (not available here): memory (needs Linux /proc/meminfo), systemd (no systemd)
```

Skipped checks never change the exit code. The `--json` output always carries a top-level `"skipped"` key (the same entries, maybe an empty list).

On Debian and Proxmox there is no reboot-required file, so the reboot check compares `/boot/vmlinuz-*` with the running kernel: a newer installed kernel gives a WARN ("restart to use it"), running the newest gives a PASS, and when there is nothing to compare it is skipped.

The `--json` version:

```json
{
  "schema_version": 1,
  "tool_version": "1.3.1",
  "host": "myserver",
  "checked_at": "2026-12-12T01:30:57Z",
  "results": [
    {
      "check": "disk:/",
      "status": "PASS",
      "detail": "/: 70.0% used (622750MB/936737MB)"
    },
    {
      "check": "memory",
      "status": "WARN",
      "detail": "Memory: 78.0% used (6712MB free / 30475MB total)"
    }
  ],
  "exit_code": 1,
  "summary": {
    "PASS": 3,
    "WARN": 1,
    "FAIL": 0
  }
}
```

## Checks

Every section is optional; the defaults below are what the tool uses when the section (or key) is missing.

| Check | Keys (defaults) | PASS / WARN / FAIL |
|---|---|---|
| `disk` | `paths` (["/"]), `warn_pct` (80), `fail_pct` (90) | under warn / over warn / over fail % used. Two paths on the same filesystem are reported once. |
| `memory` | `warn_pct` (75), `fail_pct` (90) | reads /proc/meminfo; over warn / over fail % used |
| `systemd` | `services` ([]) | listed services active; with no list: no failed units / any failed unit = FAIL |
| `containers` | `names` ([]), `runtime` ("auto") | named containers up and healthy; "auto" finds docker or podman; stopped/unhealthy/paused = FAIL, starting = WARN |
| `http` | `endpoints` ([]), `timeout` (10), `warn_ms` (2000), `fail_ms` (5000) | endpoint responds under thresholds; each endpoint may override `warn_ms`, `fail_ms`, and set `name` and `expect_status` |
| `files` | `watch` ([{path, max_age_hours (24), min_bytes (0)}]) | newest file fresh and big enough; missing path, too old or too small = FAIL. Folders: newest regular file inside, 2 levels deep, max 10,000 entries. |
| `certs` | `hosts` ([]), `warn_days` (21), `fail_days` (7) | certificate valid past warn/fail days; verification failure (including self-signed) = FAIL |
| `smart` | `devices` ([]) | smartctl reports health OK; missing smartctl, no permission or no health reported = WARN; failed health = FAIL |
| `reboot` | `enabled` (false) | off unless `enabled: true`; /var/run/reboot-required or `needs-restarting -r` exit 1 = WARN |

## Sending results to Uptime Kuma

1. In Kuma, add a monitor and choose the **Push** type (it is in the monitor types list).
2. Kuma shows a URL like `https://kuma.example/api/push/<TOKEN>?status=up&msg=OK&ping=`. Copy the whole thing.
3. In your homelab-health config:

```yaml
push:
  send: always          # always | problems
  targets:
    - type: uptime-kuma
      url: https://kuma.example/api/push/<TOKEN>
```

The tool sends that URL `status=up|down`, the worst message found and the real run time in milliseconds. Paste the URL with or without the `?status=...` part: both work. Kuma's Push monitor alarms when pings **stop** — so if this machine dies, you hear about it.

## Sending results to ntfy

Install [ntfy](https://ntfy.sh) (public server or your own) and pick a topic. In your config:

```yaml
push:
  send: changes           # your phone only rings when something changes
  targets:
    - type: ntfy
      url: https://ntfy.sh/my-homelab-topic   # server + topic
      # token: tk_...     # optional: an ntfy access token, sent as Bearer
```

Each notification has the title `homelab-health: <host> 2 FAIL, 1 WARN` (priority **high** when anything FAILed, **default** otherwise), a tag of `warning` or `white_check_mark`, and a body with one line per WARN/FAIL result. When everything passes again after a bad run you get one recovery notification: "All checks pass again."

Without `send: changes` this rings every run — on a 5-minute timer that is 288 notifications a day. Use `changes` for ntfy.

## Sending results to Healthchecks.io

Create a check on healthchecks.io (or your self-hosted healthchecks), copy its URL into:

```yaml
push:
  targets:
    - type: healthchecks
      url: https://hc-ping.com/<UUID>
```

The tool POSTs the report to that URL when healthy, and to `<url>/fail` when something is down.

## Sending results to any webhook

```yaml
push:
  targets:
    - type: webhook
      url: https://example.com/hook
```

The full `--json` report is POSTed with `Content-Type: application/json`.

Push options: `send: always` (default), `send: problems` (only when something is WARN/FAIL) or `send: changes` (only when the set of non-PASS checks differs from the last run, including the recovery run), `warn_is_down: true` to count WARN as down. Each target can override with its own `send:` key. Kuma and Healthchecks want a ping every run — they alarm when pings **stop** — so give them `send: always` (or leave it at the default) even when ntfy uses `changes`. The full report is pushed after it is printed, and push results never mix into the checks themselves. `--no-push` skips pushing, for testing a config. A push that fails prints one line to stderr and never changes the exit code. Push URLs contain your tokens and are never printed; if the config file itself is readable by other users, the tool warns you once and suggests `chmod 600`.

## Checking other machines over SSH

```yaml
hosts:
  server2:
    ssh: user@server2
    config: server2.yaml      # that machine's checks; path relative to this config
    push:                     # optional: its own push targets
      - type: uptime-kuma
        url: https://kuma.example/api/push/<TOKEN2>
```

- The remote needs **python3 3.8+** and key-based ssh (`BatchMode=yes`). Nothing is installed or written there: this file's own source is piped over stdin and the host's config is sent base64-encoded on the command line.
- `--host server2` (repeatable or comma-separated) runs only those hosts — this machine is NOT checked unless you add `local` (`--host local,server2`). With no `--host`, this machine and every host are checked. `--local-only` skips hosts.
- Results are prefixed (`server2/disk:/`) and grouped under a host heading; `--json` adds a `"host"` field.
- Each host's results go to that host's own push targets; the top-level `push:` gets only this machine's results.
- The exit code is the worst over every machine checked. An unreachable host is one FAIL result.

## Running on a schedule

**systemd timer** (every 5 minutes):

```sh
sudo cp examples/homelab-health.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now homelab-health.timer
```

Run it as your user instead (no sudo) by copying the two files into `~/.config/systemd/user/` and using `systemctl --user enable --now homelab-health.timer`. The example service runs the installed program with the config at `~/.config/homelab-health.yaml`. Its output goes to the journal, which rotates by itself — read it with `journalctl --user -u homelab-health -n 50`. Exit 1 (WARN) counts as success; exit 2 (FAIL) shows as failed.

**cron** (absolute paths):

```
*/5 * * * * /usr/local/bin/homelab-health --config /home/you/.config/homelab-health.yaml --no-color
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | everything PASS |
| 1 | at least one WARN, nothing FAIL (the systemd unit counts this as success) |
| 2 | at least one FAIL (or a config error) |

## JSON output

`--json` prints one object: `schema_version` (1), `tool_version`, `host` (hostname), `checked_at` (ISO 8601 UTC), `results` (each with `check`, `status`, `detail`, and `host` when it came from an SSH host), `skipped` (checks that cannot run here, with their reason), `exit_code` and `summary`. Within schema_version 1, fields are only ever **added** — never renamed or removed.

## CLI reference

Real `--help` output:

```
usage: homelab-health [-h] [--config CONFIG] [--json] [--no-color] [--no-push]
                      [--host HOST_NAMES] [--local-only] [--version]
                      [--check CHECKS]

Infrastructure health checker

options:
  -h, --help           show this help message and exit
  --config, -c CONFIG  Config file (YAML or JSON)
  --json               JSON output
  --no-color           Disable color
  --no-push            Skip push targets (test a config without sending)
  --host HOST_NAMES    Run only these hosts (comma-separated or repeated);
                       default: all hosts
  --local-only         Skip the hosts section (this machine only)
  --version            show program's version number and exit
  --check CHECKS       Run specific check(s); comma-separated or repeated
                       (disk,memory,systemd,containers,http)
```

## FAQ

**Does it need PyYAML?** Only for YAML configs. JSON configs work with the standard library alone.

**Does it work on macOS or Windows?** It runs, but it is a Linux tool: memory reads /proc/meminfo and the systemd check needs systemd, so on macOS and Windows those are skipped (and listed as skipped). Disk, http, files, certs and containers work.

**Why does my self-signed certificate FAIL?** There is no "ignore verification" option on purpose: a cert you cannot verify is a cert nobody checks. Replace it with a real one, or drop the host from `certs:`.

**SMART says "needs root"?** Run the timer as root (a system timer), or accept the WARN.

**Can it draw graphs or keep history?** No — that is Uptime Kuma's or Beszel's job. This tool feeds them.

## Limitations

- Made for Linux. Elsewhere (macOS, Windows, systems without systemd) the memory and systemd checks are skipped.
- `smart` needs root to read most devices; without it you get a WARN.
- Self-signed certificates report FAIL; there is no ignore-verification option.
- No graphs or history — pair it with Uptime Kuma or Beszel for that.
- `files:` folder scanning is capped at 2 directory levels and 10,000 entries.

## Running the tests

```sh
python3 -m unittest discover -p 'test*.py'
```

190 tests, no network, root, docker, systemctl, smartctl or ssh needed (all mocked).