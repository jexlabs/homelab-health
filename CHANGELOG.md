# Changelog

## 1.3.1 (2026-12-12)

- Portability: a check that cannot run on the system (no /proc/meminfo,
  no systemd, nothing to compare for restart-needed) is SKIPPED with a
  reason, never a red FAIL. Text output adds one "Skipped" line; JSON gains
  a top-level "skipped" key. Skips never change the exit code.
- Restart-needed on Debian and Proxmox (no reboot-required file): compares
  /boot/vmlinuz-* with the running kernel (natural version sort), WARN on
  a newer installed kernel, PASS when running the newest.
- systemd with a named services list on a system without systemd: one
  WARN naming the services, not a skip.
- No crash on Windows or macOS: hostname now uses platform.node(); the
  token-file warning is skipped on Windows.

## 1.3.0 (2026-12-12)

- ntfy as a push target: title, priority (high on FAIL), tags and a body
  with one line per WARN/FAIL, at most 4 KB; optional `token` sent as
  Bearer. Recovery push says "All checks pass again."
- `send: changes`: a push only fires when the set of non-PASS checks
  differs from the last run (state in $XDG_STATE_HOME/homelab-health, one
  file per machine, written atomically); includes the recovery run.
  Every target can override with its own `send:` key.
- Token-file warning: a config with push targets readable by group or
  others gets one stderr line suggesting `chmod 600`; exit code unchanged.
- The example service runs the installed program with
  `~/.config/homelab-health.yaml`, no shell wrapper and no log redirect:
  output goes to the journal. Exit 1 counts as success.

## 1.2.0 (2026-12-11)

- Push section: send results to Uptime Kuma push monitors, Healthchecks.io
  (or self-hosted) and any webhook. Options `send: always|problems` and
  `warn_is_down`; `--no-push` skips sending. The key is `send` (YAML reads
  `on:` as true). A Kuma push URL may keep its `?status=up&msg=OK&ping=`
  query from the copy: those values are replaced, not doubled. Kuma gets
  the real run time in milliseconds. A failed push prints one stderr
  line and never changes the exit code. Push URLs (which contain tokens)
  are never printed; targets are shown as "type (host)".
- Config sections: with no config file the default four run (disk,
  memory, systemd, containers); with a config file only the sections it
  contains are checked, defaults are not merged in.
- `--host` now means ONLY those hosts; add `local` (`--host local,server2`)
  to include this machine.
- Smart check: permission errors WARN with the smartctl message instead of
  FAIL; a failing health still FAILs.
- SSH diagnostics: an unreachable host's result carries the last ssh error
  line; a host config that contains `hosts:` or `push:` is refused with a
  reason before anything is sent.
- New checks, all optional sections: `files` (backup/job freshness),
  `certs` (TLS certificate expiry), `smart` (drive health via smartctl),
  `reboot` (pending restart; off unless `enabled: true`).
- SSH mode: `hosts:` checks other machines with nothing installed on them
  (this file's source is piped over stdin, config sent base64-encoded).
  Results are prefixed with the host name, `--json` gains a "host" field;
  hosts can have their own push targets; exit code is the worst over all
  machines.
- JSON report gained `schema_version`, `tool_version`, `host` and
  `checked_at`; documented as add-only within schema_version 1.
- HTTP endpoints are now validated: only url, name, warn_ms, fail_ms and
  the new expect_status are allowed; booleans, negative and warn > fail
  values are rejected with the endpoint named in the error.
- `--check disk,disk` no longer runs disk twice (duplicates removed,
  order kept).
- Two disk paths on the same filesystem are reported once
  ("same filesystem as /").
- `certs` validation: warn_days must be >= fail_days.
- Examples moved to examples/ (config.example.yaml commented section by
  section and PASSES on a normal box, config.example.json same in JSON,
  config.full.json showing every section, plus a systemd service+timer
  for a 5-minute schedule using the same config path as the quick start).
- README rewritten: works-with, quick start, real sample output, check
  table, push setup steps, SSH mode, scheduling, exit codes, JSON output,
  real --help, FAQ and honest limitations, real test count.
- Regression tests rewritten to mock run_all_checks and capture output;
  the test run prints only dots and the summary.
- http now treats 3xx as FAIL unless expect_status matches (was PASS for
  any 2xx-3xx); the old "200 <= code < 400 is OK" behaviour is gone.
- Launcher unchanged. homelab_health.py is executable again (mode 755).
- 128 tests (was 66).

## 1.1.0 (2026-12-11)

- Per-endpoint `warn_ms` / `fail_ms` are now honoured (previously the
  section-wide values silently won, so a slow endpoint could report PASS).
- `--check` accepts comma-separated lists (`--check disk,http`) as well as
  repeated flags; invalid names are rejected with the valid list shown.
- Complete, valid MIT license text (was truncated).
- Threshold sanity: percentages must be 0-100, millisecond values positive.
- Launcher resolves symlinks and quoted paths (works linked into
  `/usr/local/bin`, and in folders whose names contain spaces).
- `--version` flag; single version constant used in output and User-Agent.
- Removed dead colour helper; HTTP failures report the real reason.

## 1.0.0

- First release: disk, memory, systemd, container and HTTP checks;
  YAML/JSON config; color or JSON output; exit codes 0/1/2; 60 tests.