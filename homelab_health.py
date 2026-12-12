#!/usr/bin/env python3
"""homelab-health: configurable infrastructure health checker."""
__version__ = "1.3.1"
import argparse, base64, json, os, platform, re, shutil, stat, subprocess, sys, tempfile, time
from urllib.request import urlopen, Request
from urllib.error import URLError, HTTPError

try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
EXIT_OK, EXIT_WARN, EXIT_FAIL = 0, 1, 2

# Paths a check cannot work without; module constants so tests can move them.
MEMINFO = "/proc/meminfo"
REBOOT_REQUIRED = "/var/run/reboot-required"
BOOT_DIR = "/boot"

RESET, RED, GREEN, YELLOW, BOLD, CYAN = "\033[0m", "\033[31m", "\033[32m", "\033[33m", "\033[1m", "\033[36m"

DEFAULTS = {
    "disk": {"paths": ["/"], "warn_pct": 80, "fail_pct": 90},
    "memory": {"warn_pct": 75, "fail_pct": 90},
    "systemd": {"services": []},
    "containers": {"names": [], "runtime": "auto"},
    "http": {"endpoints": [], "timeout": 10, "warn_ms": 2000, "fail_ms": 5000},
    "files": {"watch": []},
    "certs": {"hosts": [], "warn_days": 21, "fail_days": 7},
    "smart": {"devices": []},
    "reboot": {"enabled": False},
}

VALID_SECTIONS = set(DEFAULTS.keys()) | {"push", "hosts"}

_PUSH_DEFAULTS = {"send": "always", "warn_is_down": False, "targets": []}
_PUSH_TYPES = ("uptime-kuma", "healthchecks", "webhook", "ntfy")
_SEND_MODES = ("always", "problems", "changes")

# Per-section allowed keys and their expected types
_SECTION_KEYS = {
    "disk": {"paths": list, "warn_pct": (int, float), "fail_pct": (int, float)},
    "memory": {"warn_pct": (int, float), "fail_pct": (int, float)},
    "systemd": {"services": list},
    "containers": {"names": list, "runtime": str},
    "http": {"endpoints": list, "timeout": (int, float), "warn_ms": (int, float), "fail_ms": (int, float)},
    "push": {"send": str, "warn_is_down": bool, "targets": list},
    "files": {"watch": list},
    "certs": {"hosts": list, "warn_days": (int, float), "fail_days": (int, float)},
    "smart": {"devices": list},
    "reboot": {"enabled": bool},
}

def _validate_hosts(hosts):
    """Validate the hosts section: name -> {ssh, config, push}."""
    if not isinstance(hosts, dict):
        raise ValueError(f"Section 'hosts' must be a mapping of name -> settings, got {type(hosts).__name__}")
    for name, hcfg in hosts.items():
        if not isinstance(name, str) or not HOST_NAME_RE.match(name):
            raise ValueError(f"Host name {name!r}: only letters, digits, '-' and '_' allowed")
        if not isinstance(hcfg, dict):
            raise ValueError(f"Host '{name}': must be a mapping with 'ssh'")
        for key in hcfg:
            if key not in ("ssh", "config", "push"):
                raise ValueError(f"Host '{name}': unknown key '{key}'")
        ssh = hcfg.get("ssh")
        if not isinstance(ssh, str) or not ssh or ssh.startswith("-"):
            raise ValueError(f"Host '{name}': 'ssh' must be a non-empty string not starting with '-'")
        if "config" in hcfg and (not isinstance(hcfg["config"], str) or not hcfg["config"]):
            raise ValueError(f"Host '{name}': 'config' must be a non-empty string")
        if "push" in hcfg:
            push = hcfg["push"]
            if isinstance(push, dict):
                push = push.get("targets", [])
            if not isinstance(push, list):
                raise ValueError(f"Host '{name}': 'push' must be a list of targets")
            for i, t in enumerate(push):
                _validate_push({"targets": [t]}, what=f"hosts.{name} push")


def _validate_url(url, what):
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise ValueError(f"{what}: url must start with http:// or https://")

def _validate_push(push, what="push"):
    """Validate a push section (mapping with on/warn_is_down/targets)."""
    if not isinstance(push, dict):
        raise ValueError(f"Section '{what}' must be a mapping, got {type(push).__name__}")
    for key in push:
        if key not in ("send", "warn_is_down", "targets"):
            raise ValueError(f"Unknown key '{key}' in section '{what}'")
    if push.get("send", "always") not in _SEND_MODES:
        raise ValueError(f"'{what}.send' must be one of {', '.join(_SEND_MODES)}, got {push['send']!r}")
    w = push.get("warn_is_down", False)
    if not isinstance(w, bool):
        raise ValueError(f"'{what}.warn_is_down' must be true or false, got {type(w).__name__}")
    targets = push.get("targets", [])
    if not isinstance(targets, list):
        raise ValueError(f"'{what}.targets' must be a list, got {type(targets).__name__}")
    for i, t in enumerate(targets):
        label = f"{what} target {i}"
        if not isinstance(t, dict):
            raise ValueError(f"{label}: must be a mapping with 'type' and 'url'")
        for k in t:
            if k not in ("type", "url", "token", "send"):
                raise ValueError(f"{label}: unknown key '{k}'")
        if t.get("type") not in _PUSH_TYPES:
            raise ValueError(f"{label}: 'type' must be one of {', '.join(_PUSH_TYPES)}, got {t.get('type')!r}")
        _validate_url(t.get("url"), label)
        if "token" in t and not isinstance(t["token"], str):
            raise ValueError(f"{label}: 'token' must be a string")
        if "send" in t:
            if t["send"] not in _SEND_MODES:
                raise ValueError(f"{label}: 'send' must be one of {', '.join(_SEND_MODES)}, got {t['send']!r}")

def _validate_section(section, values):
    """Validate a config section's keys and types. Raise ValueError on problems."""
    allowed = _SECTION_KEYS.get(section, {})
    if not isinstance(values, dict):
        raise ValueError(f"Section '{section}' must be a mapping, got {type(values).__name__}")
    for key, val in values.items():
        if key not in allowed:
            raise ValueError(f"Unknown key '{key}' in section '{section}'")
        expected = allowed[key]
        if expected is list and not isinstance(val, list):
            raise ValueError(f"Key '{key}' in section '{section}' must be a list, got {type(val).__name__}")
        elif expected is not list and not isinstance(val, expected):
            raise ValueError(f"Key '{key}' in section '{section}' must be {expected}, got {type(val).__name__}")
    # Validate list entry types
    if section == "disk":
        for i, p in enumerate(values.get("paths", [])):
            if not isinstance(p, str):
                raise ValueError(f"Path {i} in section 'disk' must be a string, got {type(p).__name__}")
    elif section == "systemd":
        for i, s in enumerate(values.get("services", [])):
            if not isinstance(s, str):
                raise ValueError(f"Service {i} in section 'systemd' must be a string, got {type(s).__name__}")
    elif section == "containers":
        for i, n in enumerate(values.get("names", [])):
            if not isinstance(n, str):
                raise ValueError(f"Container name {i} in section 'containers' must be a string, got {type(n).__name__}")
    elif section == "http":
        d = DEFAULTS["http"]
        for i, ep in enumerate(values.get("endpoints", [])):
            if isinstance(ep, str):
                continue
            if not isinstance(ep, dict):
                label = ep if isinstance(ep, str) else type(ep).__name__
                raise ValueError(f"http endpoint {i} ({label}): must be a string or a mapping")
            label = ep.get("name") or ep.get("url") or "?"
            for k in ep:
                if k not in ("url", "name", "warn_ms", "fail_ms", "expect_status"):
                    raise ValueError(f"http endpoint {i} ({label}): unknown key '{k}'")
            url = ep.get("url")
            if not isinstance(url, str) or not url:
                raise ValueError(f"http endpoint {i} ({label}): must have a non-empty string 'url'")
            if "name" in ep and not isinstance(ep["name"], str):
                raise ValueError(f"http endpoint {i} ({label}): 'name' must be a string")
            for k in ("warn_ms", "fail_ms", "timeout"):
                if k in ep:
                    v = ep[k]
                    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                        raise ValueError(f"http endpoint {i} ({label}): '{k}' must be a positive number")
            if "expect_status" in ep:
                es = ep["expect_status"]
                ok = (isinstance(es, int) and not isinstance(es, bool) and 100 <= es <= 599) or \
                     (isinstance(es, str) and es.isdigit() and 100 <= int(es) <= 599)
                if not ok:
                    raise ValueError(f"http endpoint {i} ({label}): 'expect_status' must be an HTTP status code like 200")
        warn_eff = values.get("warn_ms", d["warn_ms"])
        fail_eff = values.get("fail_ms", d["fail_ms"])
        for i, ep in enumerate(values.get("endpoints", [])):
            if isinstance(ep, dict):
                label = ep.get("name") or ep.get("url") or "?"
                w = ep.get("warn_ms", warn_eff)
                f = ep.get("fail_ms", fail_eff)
                if w > f:
                    raise ValueError(f"http endpoint {i} ({label}): warn_ms ({w}) > fail_ms ({f})")
    elif section == "files":
        for i, item in enumerate(values.get("watch", [])):
            if not isinstance(item, dict):
                raise ValueError(f"files entry {i}: must be a mapping with 'path'")
            for k in item:
                if k not in ("path", "max_age_hours", "min_bytes"):
                    raise ValueError(f"files entry {i}: unknown key '{k}'")
            if not isinstance(item.get("path"), str) or not item.get("path"):
                raise ValueError(f"files entry {i}: must have a non-empty string 'path'")
            for k in ("max_age_hours", "min_bytes"):
                if k in item:
                    v = item[k]
                    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                        raise ValueError(f"files entry {i}: '{k}' must be a number >= 0")
    elif section == "certs":
        for i, h in enumerate(values.get("hosts", [])):
            if not isinstance(h, str) or not h:
                raise ValueError(f"certs host {i}: must be a non-empty string")
    elif section == "smart":
        for i, dev in enumerate(values.get("devices", [])):
            if not isinstance(dev, str) or not dev:
                raise ValueError(f"smart device {i}: must be a non-empty string")

def _validate_numeric_keys(section, values):
    """Reject booleans for numeric keys, warn > fail, and impossible thresholds."""
    for key in ("warn_pct", "fail_pct", "warn_ms", "fail_ms", "timeout"):
        if key in values and isinstance(values[key], bool):
            raise ValueError(f"Key '{key}' in section '{section}' must be numeric, not bool")
    for key in ("warn_pct", "fail_pct"):
        if key in values and not (0 < values[key] <= 100):
            raise ValueError(f"Key '{key}' in section '{section}' must be between 0 and 100, got {values[key]}")
    for key in ("warn_ms", "fail_ms", "timeout"):
        if key in values and values[key] <= 0:
            raise ValueError(f"Key '{key}' in section '{section}' must be positive, got {values[key]}")
    if "warn_pct" in values and "fail_pct" in values:
        if values["warn_pct"] > values["fail_pct"]:
            raise ValueError(f"Section '{section}': warn_pct ({values['warn_pct']}) > fail_pct ({values['fail_pct']})")
    if "warn_ms" in values and "fail_ms" in values:
        if values["warn_ms"] > values["fail_ms"]:
            raise ValueError(f"Section '{section}': warn_ms ({values['warn_ms']}) > fail_ms ({values['fail_ms']})")

def load_config(path):
    """Load config from YAML or JSON file. With no file, the default
    checks (disk, memory, failed systemd units, containers) are configured;
    WITH a file, only the sections it contains are checked (no defaults)."""
    if path is None:
        cfg = {k: dict(v) for k, v in DEFAULTS.items()}
        # With no config file, only the default four are configured.
        for section in ("http", "files", "certs", "smart", "reboot"):
            cfg.pop(section, None)
        return cfg
    cfg = {}
    with open(path) as f:
        if path.endswith(('.yaml', '.yml')):
            if not HAS_YAML:
                raise RuntimeError("PyYAML is required for YAML config files. Install with: pip install pyyaml")
            data = yaml.safe_load(f) or {}
        else:
            data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("Config file must contain a mapping at the top level")
    for section, values in data.items():
        if section not in VALID_SECTIONS:
            raise ValueError(f"Unknown config section: {section}")
        if values is None:
            # Present but null: run this check with its default keys.
            if section in DEFAULTS:
                cfg[section] = dict(DEFAULTS[section])
            continue
        if section == "hosts":
            _validate_hosts(values)
            cfg["hosts"] = values
            continue
        if section == "push":
            _validate_push(values)
            cfg["push"] = dict(values)
            continue
        _validate_section(section, values)
        merged = dict(DEFAULTS[section])
        if isinstance(values, dict):
            merged.update(values)
        cfg[section] = merged
    # Post-merge validation: reject booleans for numeric keys and warn > fail
    for section in ("disk", "memory", "http", "certs"):
        if section in cfg:
            _validate_numeric_keys(section, cfg[section])
    if "certs" in cfg:
        wd, fd = cfg["certs"].get("warn_days"), cfg["certs"].get("fail_days")
        if wd is not None and fd is not None and wd < fd:
            raise ValueError(f"Section 'certs': warn_days ({wd}) < fail_days ({fd})")
    return cfg

def _run(cmd, timeout=10):
    """Run command, return (returncode, stdout, stderr)."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError, PermissionError, OSError):
        return 1, "", "command failed"

def check_disk(cfg):
    results = []
    warn_pct, fail_pct = cfg.get("warn_pct", 80), cfg.get("fail_pct", 90)
    seen = {}  # st_dev -> first path reported on that filesystem
    for p in cfg.get("paths", ["/"]):
        try:
            st = os.stat(p)
            if st.st_dev in seen:
                results.append({"check": f"disk:{p}", "status": PASS,
                                "detail": f"same filesystem as {seen[st.st_dev]}"})
                continue
            u = shutil.disk_usage(p)
            seen[st.st_dev] = p
            denom = u.used + u.free
            pct = round((u.used / denom) * 100, 1) if denom > 0 else 0.0
            status = FAIL if pct >= fail_pct else WARN if pct >= warn_pct else PASS
            detail = f"{p}: {pct}% used ({u.used//1024//1024}MB/{u.total//1024//1024}MB)"
        except OSError as e:
            status, detail = FAIL, f"{p}: {e}"
        results.append({"check": f"disk:{p}", "status": status, "detail": detail})
    return results

def check_memory(cfg):
    warn_pct, fail_pct = cfg.get("warn_pct", 75), cfg.get("fail_pct", 90)
    meminfo = {}
    try:
        with open(MEMINFO) as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    meminfo[parts[0].rstrip(':')] = int(parts[1])
    except FileNotFoundError:
        # Not a Linux box (or a container without /proc): no way to check.
        return [_skip("memory", "needs Linux /proc/meminfo")]
    except (OSError, ValueError):
        # The file exists but cannot be read or parsed: that IS a problem.
        return [{"check": "memory", "status": FAIL, "detail": f"cannot read {MEMINFO}"}]
    total = meminfo.get("MemTotal", 0)
    available = meminfo.get("MemAvailable", 0)
    if total == 0:
        return [{"check": "memory", "status": FAIL, "detail": "MemTotal=0"}]
    used_pct = round(((total - available) / total) * 100, 1)
    status = FAIL if used_pct >= fail_pct else WARN if used_pct >= warn_pct else PASS
    detail = f"Memory: {used_pct}% used ({available//1024}MB free / {total//1024}MB total)"
    return [{"check": "memory", "status": status, "detail": detail}]

def _systemd_present():
    """True only when systemd is really running here: the program exists
    AND the system has it as init (a container may have systemctl but
    no systemd)."""
    return shutil.which("systemctl") is not None and os.path.isdir("/run/systemd/system")

def check_systemd(cfg):
    results = []
    services = cfg.get("services", [])
    if services:
        if not _systemd_present():
            # The user asked for named services: one WARN, not a skip.
            return [{"check": "systemd:services", "status": WARN,
                     "detail": f"no systemd on this system, cannot watch: {', '.join(services)}"}]
        for svc in services:
            rc, out, err = _run(["systemctl", "is-active", svc])
            state = (out or err or "unknown").strip()
            if rc == 0 and state == "active":
                results.append({"check": f"systemd:{svc}", "status": PASS, "detail": f"{svc} is active"})
            else:
                results.append({"check": f"systemd:{svc}", "status": FAIL, "detail": f"{svc}: {state}"})
    else:
        if not _systemd_present():
            return [_skip("systemd", "no systemd")]
        rc, out, err = _run(["systemctl", "--failed", "--no-legend", "--plain"])
        if rc != 0:
            results.append({"check": "systemd:failed", "status": FAIL, "detail": f"systemctl --failed: {err}"})
        elif out:
            units = [l.split()[0] for l in out.splitlines() if l.strip()]
            results.append({"check": "systemd:failed", "status": FAIL, "detail": f"Failed units: {', '.join(units)}"})
        else:
            results.append({"check": "systemd:failed", "status": PASS, "detail": "No failed units"})
    return results

def _detect_runtime(cfg):
    rt = cfg.get("runtime", "auto")
    if rt != "auto":
        return rt
    for r in ("docker", "podman"):
        if shutil.which(r):
            return r
    return None

def check_containers(cfg):
    results = []
    names = cfg.get("names", [])
    runtime = _detect_runtime(cfg)
    if not runtime:
        if names:
            return [{"check": "containers", "status": FAIL, "detail": "no container runtime found"}]
        return results
    rc, out, _ = _run([runtime, "ps", "--format", "{{.Names}}\t{{.Status}}", "-a"])
    if rc != 0:
        return [{"check": "containers", "status": FAIL, "detail": f"{runtime} ps failed"}]
    running = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            running[parts[0]] = parts[1]
    def _container_status(name):
        if name not in running:
            return FAIL, f"{name}: not found"
        st = running[name]
        if not st.startswith("Up"):
            return FAIL, f"{name}: {st}"
        if "(unhealthy)" in st:
            return FAIL, f"{name}: {st}"
        if "(Paused)" in st:
            return FAIL, f"{name}: {st}"
        if "health: starting" in st or "(starting)" in st:
            return WARN, f"{name}: {st}"
        return PASS, f"{name}: {st}"
    if names:
        for n in names:
            s, d = _container_status(n)
            results.append({"check": f"container:{n}", "status": s, "detail": d})
    else:
        if not running:
            return results
        statuses = []
        for n, st in running.items():
            s, d = _container_status(n)
            statuses.append((s, d))
        worst = FAIL if any(s == FAIL for s, _ in statuses) else WARN if any(s == WARN for s, _ in statuses) else PASS
        non_pass = [(n, d) for s, d in statuses if s != PASS]
        if non_pass:
            results.append({"check": "containers", "status": worst, "detail": f"{len(running)} containers; issues: {'; '.join(d for _, d in non_pass)}"})
        else:
            results.append({"check": "containers", "status": PASS, "detail": f"{len(running)} containers running"})
    return results

def check_http(cfg):
    results = []
    endpoints = cfg.get("endpoints", [])
    d = DEFAULTS["http"]
    timeout = cfg.get("timeout", d["timeout"])
    warn_ms = cfg.get("warn_ms", d["warn_ms"])
    fail_ms = cfg.get("fail_ms", d["fail_ms"])
    for ep in endpoints:
        url = ep if isinstance(ep, str) else ep.get("url", "")
        name = ep.get("name", url) if isinstance(ep, dict) else url
        # Per-endpoint thresholds and expected status override section values.
        if isinstance(ep, dict):
            warn_ms_ep = ep.get("warn_ms", warn_ms)
            fail_ms_ep = ep.get("fail_ms", fail_ms)
            expect = ep.get("expect_status")
            expect = int(expect) if expect is not None else 200
        else:
            warn_ms_ep, fail_ms_ep, expect = warn_ms, fail_ms, 200
        t0 = time.monotonic()
        try:
            req = Request(url, method="GET")
            req.add_header("User-Agent", f"homelab-health/{__version__}")
            resp = urlopen(req, timeout=timeout)
            elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
            code = resp.getcode()
            if code == expect:
                status = FAIL if elapsed_ms >= fail_ms_ep else WARN if elapsed_ms >= warn_ms_ep else PASS
                detail = f"{code} in {elapsed_ms}ms"
            else:
                status, detail = FAIL, f"HTTP {code} (expected {expect}) in {elapsed_ms}ms"
        except HTTPError as e:
            elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
            status, detail = FAIL, f"HTTP {e.code} in {elapsed_ms}ms"
        except Exception as e:
            elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
            reason = getattr(e, "reason", None) or str(e) or e.__class__.__name__
            status, detail = FAIL, f"unreachable ({reason}) in {elapsed_ms}ms"
        results.append({"check": f"http:{name}", "status": status, "detail": detail})
    return results

def check_files(cfg):
    """Backup/job freshness: newest file in a watched path."""
    import glob as _glob
    results = []
    watch = cfg.get("watch", [])
    for i, item in enumerate(watch):
        path = item.get("path", "")
        max_age = item.get("max_age_hours", 24)
        min_bytes = item.get("min_bytes", 0)
        label = path or f"<entry {i}>"
        try:
            st = os.stat(path)
        except OSError as e:
            results.append({"check": f"files:{path}", "status": FAIL, "detail": f"missing ({e.strerror or e})"})
            continue
        newest, newest_age, newest_size = None, None, 0
        if os.path.isfile(path):
            newest = path
            newest_age = time.time() - st.st_mtime
            newest_size = st.st_size
        else:
            candidates = [path]
            seen_entries = 0
            while candidates and seen_entries < 10000:
                d = candidates.pop(0)
                try:
                    with os.scandir(d) as it:
                        for entry in it:
                            seen_entries += 1
                            if seen_entries > 10000:
                                break
                            if entry.is_file(follow_symlinks=False):
                                est = entry.stat(follow_symlinks=False)
                                if newest is None or est.st_mtime > newest_age:
                                    newest, newest_age = entry.path, time.time() - est.st_mtime
                                    newest_size = est.st_size
                            if entry.is_dir(follow_symlinks=False) or stat.S_ISDIR(entry.stat(follow_symlinks=False).st_mode):
                                candidates.append(entry.path)
                except OSError:
                    continue
            if len(candidates) >= 2:
                newest = newest  # depth cap: only first 2 levels were queued
        if newest is None:
            results.append({"check": f"files:{label}", "status": FAIL, "detail": "no files found"})
            continue
        size = newest_size
        hours = round(newest_age / 3600, 1)
        base = os.path.basename(newest)
        detail = f"newest file {hours} h old ({base})"
        if hours > max_age:
            status = FAIL
        elif size < min_bytes:
            status = FAIL
            detail += f" (< min_bytes {min_bytes})"
        else:
            status = PASS
        results.append({"check": f"files:{label}", "status": status, "detail": detail})
    return results

def _cert_info(host_port, timeout=10):
    import socket, ssl
    host, _, port = host_port.partition(":")
    port = int(port or 443)
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            return tls.getpeercert()

def check_certs(cfg):
    """TLS certificate expiry. Verification failure = FAIL (self-signed included)."""
    import datetime
    results = []
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    warn_days = cfg.get("warn_days", 21)
    fail_days = cfg.get("fail_days", 7)
    for host in cfg.get("hosts", []):
        try:
            cert = _cert_info(host)
            not_after = cert.get("notAfter", "")
            expiry = datetime.datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z")
            days = round((expiry - now).total_seconds() / 86400)
            status = FAIL if days < fail_days else WARN if days < warn_days else PASS
            results.append({"check": f"cert:{host}", "status": status,
                            "detail": f"expires in {days} days ({expiry:%Y-%m-%d})"})
        except Exception as e:
            reason = str(e) or e.__class__.__name__
            results.append({"check": f"cert:{host}", "status": FAIL, "detail": f"cannot verify ({reason})"})
    return results

def check_smart(cfg):
    """Drive health via smartctl. Missing tool or no permission = WARN."""
    results = []
    for dev in cfg.get("devices", []):
        if not shutil.which("smartctl"):
            results.append({"check": f"smart:{dev}", "status": WARN, "detail": "smartctl not installed"})
            continue
        rc, out, err = _run(["smartctl", "-j", dev])
        if rc != 0 and not out:
            if "permission" in (err or "").lower() or rc == 2:
                results.append({"check": f"smart:{dev}", "status": WARN,
                                "detail": "needs root (run with sudo or use a root timer)"})
            else:
                results.append({"check": f"smart:{dev}", "status": WARN, "detail": f"smartctl failed: {err or rc}"})
            continue
        try:
            data = json.loads(out)
        except ValueError:
            results.append({"check": f"smart:{dev}", "status": WARN, "detail": "smartctl output not JSON"})
            continue
        smart_status = data.get("smart_status")
        if smart_status is None:
            # smartctl -j prints JSON even on failure; the reason is in
            # its "messages" list (seen on a real machine as a normal user).
            msgs = []
            lists = [data.get("messages")]
            sc = data.get("smartctl")
            if isinstance(sc, dict):
                lists.append(sc.get("messages"))
            for mlist in lists:
                for m in (mlist or []):
                    if isinstance(m, dict) and m.get("string"):
                        msgs.append(str(m["string"]))
            first = msgs[0] if msgs else ""
            low = first.lower()
            if "permission denied" in low:
                results.append({"check": f"smart:{dev}", "status": WARN,
                                "detail": f"needs root ({first})"})
            elif "no such" in low:
                results.append({"check": f"smart:{dev}", "status": FAIL,
                                "detail": f"no such device ({first})"})
            elif first:
                results.append({"check": f"smart:{dev}", "status": WARN, "detail": first})
            else:
                results.append({"check": f"smart:{dev}", "status": WARN, "detail": "health not reported"})
        elif smart_status.get("passed") is True:
            results.append({"check": f"smart:{dev}", "status": PASS, "detail": "SMART health OK"})
        else:
            results.append({"check": f"smart:{dev}", "status": FAIL, "detail": "SMART health FAILED"})
    return results

def _natural_key(s):
    """'6.8.12-10-pve' -> (6, 8, 12, -10, 'pve'): numbers compare as
    numbers, text as text, so -10 sorts before -4."""
    return tuple(int(p) if p.isdigit() else p.lower()
                 for p in re.split(r"(\d+)", str(s)) if p)

def _installed_kernels():
    """Kernel versions installed under BOOT_DIR, newest first, or None
    when there is nothing to compare (no /boot/vmlinuz-* files)."""
    import glob
    versions = []
    for path in glob.glob(os.path.join(BOOT_DIR, "vmlinuz-*")):
        name = os.path.basename(path)
        version = name[len("vmlinuz-"):]
        if version:
            versions.append(version)
    if not versions:
        return None
    return sorted(set(versions), key=_natural_key, reverse=True)

def check_reboot(cfg):
    """Pending restart after updates."""
    results = []
    if not cfg.get("enabled", False):
        return results
    if os.path.exists(REBOOT_REQUIRED):
        pkgs = ""
        try:
            with open(REBOOT_REQUIRED + ".pkgs") as f:
                pkgs = f.read().strip()
        except OSError:
            pass
        detail = "restart required after updates" + (f" ({pkgs})" if pkgs else "")
        results.append({"check": "reboot", "status": WARN, "detail": detail})
        return results
    if shutil.which("needs-restarting"):
        rc, out, err = _run(["needs-restarting", "-r"])
        if rc == 1:
            results.append({"check": "reboot", "status": WARN, "detail": "restart pending (needs-restarting -r)"})
        else:
            results.append({"check": "reboot", "status": PASS, "detail": "no restart pending"})
        return results
    # Debian and Proxmox create neither file: compare /boot kernels.
    if sys.platform.startswith("linux"):
        kernels = _installed_kernels()
        running = platform.release()
        if kernels and running in kernels:
            newest = kernels[0]
            if newest != running:
                results.append({"check": "reboot", "status": WARN,
                                "detail": f"new kernel {newest} installed, running {running}: restart to use it"})
            else:
                results.append({"check": "reboot", "status": PASS, "detail": "running the newest installed kernel"})
            return results
    results.append(_skip("reboot", "cannot tell on this system"))
    return results

ALL_CHECKS = {
    "disk": check_disk,
    "memory": check_memory,
    "systemd": check_systemd,
    "containers": check_containers,
    "http": check_http,
    "files": check_files,
    "certs": check_certs,
    "smart": check_smart,
    "reboot": check_reboot,
}

def _skip(check, reason):
    """A check that cannot run here. Marked so run_all_checks can move it
    into the 'skipped' list instead of the results."""
    return {"_skip": check, "_reason": reason}

def run_all_checks(cfg, checks=None):
    """Run specified checks (or all configured), return list of results.
    A check that cannot work on this system is moved out of the results
    into run_all_checks.skipped (list), so old callers still work; skips
    never change the exit code."""
    results = []
    run_all_checks.skipped = []
    sections = checks or list(ALL_CHECKS.keys())
    for section in sections:
        fn = ALL_CHECKS.get(section)
        if fn and section in cfg:
            section_results = fn(cfg[section])
            if checks and not section_results:
                section_results = [{"check": section, "status": WARN, "detail": f"{section}: nothing to check"}]
            for r in section_results:
                if "_skip" in r:
                    run_all_checks.skipped.append({"check": r["_skip"], "reason": r["_reason"]})
                else:
                    results.append(r)
    return results

run_all_checks.skipped = []

def compute_exit_code(results):
    statuses = {r["status"] for r in results}
    if FAIL in statuses:
        return EXIT_FAIL
    if WARN in statuses:
        return EXIT_WARN
    return EXIT_OK

def format_report(results, use_color=True, title=None, skipped=None):
    """Format results as a clean terminal report. 'skipped' lists checks
    that cannot run here; one extra line is printed when anything was."""
    if use_color:
        clr_reset, clr_green, clr_yellow, clr_red, clr_bold, clr_cyan = RESET, GREEN, YELLOW, RED, BOLD, CYAN
    else:
        clr_reset = clr_green = clr_yellow = clr_red = clr_bold = clr_cyan = ""
    lines = []
    head = title or "homelab-health report"
    lines.append(f"{clr_bold}{clr_cyan}═══ {head} ═══{clr_reset}")
    by_host = {}
    local = []
    for res in results:
        h = res.get("host")
        if h:
            by_host.setdefault(h, []).append(res)
        else:
            local.append(res)
    if local:
        lines.extend(_format_rows(local, clr_reset, clr_green, clr_yellow, clr_red))
    for h in sorted(by_host):
        lines.append(f"{clr_bold}── {h} ──{clr_reset}")
        lines.extend(_format_rows(by_host[h], clr_reset, clr_green, clr_yellow, clr_red))
    counts = {}
    for res in results:
        counts[res["status"]] = counts.get(res["status"], 0) + 1
    summary_parts = []
    for s in [PASS, WARN, FAIL]:
        if s in counts:
            summary_parts.append(f"{counts[s]} {s}")
    lines.append(f"{clr_bold}Summary:{clr_reset} {', '.join(summary_parts) or 'no checks run'}")
    if skipped:
        skipped_text = ", ".join(f"{s['check']} ({s['reason']})" for s in skipped)
        lines.append(f"Skipped (not available here): {skipped_text}")
    return "\n".join(lines)

def _format_rows(results, clr_reset, clr_green, clr_yellow, clr_red):
    lines = []
    for res in results:
        s = res["status"]
        if s == PASS:
            icon = f"{clr_green}✔ PASS{clr_reset}"
        elif s == WARN:
            icon = f"{clr_yellow}⚠ WARN{clr_reset}"
        else:
            icon = f"{clr_red}✘ FAIL{clr_reset}"
        lines.append(f"  [{icon}] {res['check']}: {res['detail']}")
    return lines

def format_json(results, meta=None, skipped=None):
    """Return machine-readable JSON output (schema_version 1: fields are only added, never renamed)."""
    report = {
        "schema_version": 1,
        "tool_version": __version__,
        "host": platform.node(),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "results": results,
        "skipped": skipped or [],
        "exit_code": compute_exit_code(results),
        "summary": {s: sum(1 for r in results if r["status"] == s) for s in [PASS, WARN, FAIL]},
    }
    if meta:
        report.update(meta)
    return json.dumps(report, indent=2)

def _ntfy_body(results):
    """One line per WARN/FAIL result, at most 4 KB."""
    lines = []
    for r in results:
        if r["status"] in (WARN, FAIL):
            detail = str(r.get("detail", ""))[:200]
            lines.append(f"[{r['status']}] {r['check']}: {detail}".rstrip())
    body = "\n".join(lines)
    while len(body.encode("utf-8")) > 4096 and body.count("\n"):
        body = body[:body.rfind("\n")]
    return body

def _state_dir():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    d = os.path.join(base, "homelab-health")
    os.makedirs(d, exist_ok=True)
    return d

def _load_state(name):
    """Last run's non-PASS set for a machine; None on first run or broken file."""
    try:
        with open(os.path.join(_state_dir(), f"last-{name}.json")) as f:
            data = json.load(f)
        if isinstance(data, list):
            return sorted((str(x[0]), str(x[1])) for x in data)
    except (OSError, ValueError, TypeError):
        pass
    return None

def _save_state(name, bad):
    path = os.path.join(_state_dir(), f"last-{name}.json")
    try:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
        with os.fdopen(fd, "w") as f:
            json.dump(sorted([list(x) for x in bad]), f)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        try:
            os.unlink(tmp)
        except (OSError, NameError):
            pass

def _bad_set(results):
    """(check, status) pairs for every non-PASS result."""
    return sorted((str(r.get("check", "?")), r.get("status", "?")) for r in results if r["status"] != PASS)

def _push_target_label(target):
    """Safe label that never shows the token: 'uptime-kuma (kuma.example)'."""
    ttype = target.get("type", "?")
    try:
        from urllib.parse import urlparse
        host = urlparse(target.get("url", "")).hostname or "?"
    except Exception:
        host = "?"
    return f"{ttype} ({host})"

def _push_summary(results):
    """Short human summary like '2 FAIL: disk:/, container:web', max 200 chars."""
    bad = [r["check"] for r in results if r["status"] in (WARN, FAIL)]
    from urllib.parse import quote
    if not bad:
        return "ok"
    msg = f"{len(bad)} {'FAIL' if any(r['status'] == FAIL for r in results) else 'WARN'}: " + ", ".join(bad)
    while len(msg) > 200:
        msg = msg[:-1]
    return msg

def push_results(push, results, no_push=False, duration_ms=0, state_name=None):
    """Send results to push targets. Never changes the exit code.
    Push URLs (secrets) are never printed. duration_ms is the run's real
    duration in ms, sent as Kuma's ping parameter. send=changes only sends
    when the non-PASS set differs from the last run (one state file per
    machine). A target may override send with its own 'send' key."""
    if no_push or not push:
        return
    if isinstance(push, dict):
        send = push.get("send", "always")
        warn_is_down = push.get("warn_is_down", False)
        targets = push.get("targets", [])
    else:  # plain list of targets (host push sections)
        send, warn_is_down, targets = "always", False, push
    report = {
        "schema_version": 1,
        "tool_version": __version__,
        "host": platform.node(),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "results": results,
        "exit_code": compute_exit_code(results),
        "summary": {s: sum(1 for r in results if r["status"] == s) for s in [PASS, WARN, FAIL]},
    }
    any_down = any(r["status"] == FAIL or (warn_is_down and r["status"] == WARN) for r in results)

    # send=changes: compare the non-PASS set with the last run's.
    changed = None
    if state_name and (send == "changes" or any(isinstance(t, dict) and t.get("send") == "changes" for t in targets)):
        bad = _bad_set(results)
        last = _load_state(state_name)
        changed = (last is None and bool(bad)) or (last is not None and last != bad)
    elif send == "changes":
        # No state name (should not happen): never silence a target.
        changed = True

    for target in targets:
        label = _push_target_label(target)
        ttype, url = target.get("type"), target.get("url", "")
        tsend = target.get("send", send)
        try:
            if tsend == "changes" and not changed:
                continue
            if tsend == "problems" and not any_down:
                continue
            if ttype == "ntfy":
                nfail = sum(1 for r in results if r["status"] == FAIL)
                nwarn = sum(1 for r in results if r["status"] == WARN)
                host = platform.node()
                title = (f"homelab-health: {host} {nfail} FAIL, {nwarn} WARN"
                         if (nfail or nwarn) else f"homelab-health: {host} all checks pass")
                body = _ntfy_body(results) if (nfail or nwarn) else "All checks pass again."
                req = Request(url, data=body.encode("utf-8") if body else None, method="POST")
                req.add_header("Title", title)
                req.add_header("Priority", "high" if nfail else "default")
                req.add_header("Tags", "warning" if nfail or nwarn else "white_check_mark")
                token = target.get("token")
                if token:
                    req.add_header("Authorization", f"Bearer {token}")
                req.add_header("User-Agent", f"homelab-health/{__version__}")
                urlopen(req, timeout=10)
            elif ttype == "uptime-kuma":
                from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
                msg = _push_summary(results)
                # A Kuma push URL is often pasted whole, with the query
                # "?status=up&msg=OK&ping=" already on it. Drop any
                # status/msg/ping from the pasted query, keep the rest,
                # then add ours last so they are the ones Kuma reads.
                parts = urlsplit(url)
                kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                        if k not in ("status", "msg", "ping")]
                kept.append(("status", "down" if any_down else "up"))
                kept.append(("msg", msg))
                kept.append(("ping", str(duration_ms)))
                query = urlencode(kept)
                full = urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
                req = Request(full, method="GET")
                req.add_header("User-Agent", f"homelab-health/{__version__}")
                urlopen(req, timeout=10)
            elif ttype == "healthchecks":
                body = json.dumps(report)
                if len(body.encode("utf-8")) > 10240:
                    body = json.dumps({"summary": report["summary"], "exit_code": report["exit_code"]})
                post_url = url + "/fail" if any_down else url
                req = Request(post_url, data=body.encode("utf-8"), method="POST")
                req.add_header("Content-Type", "text/plain")
                req.add_header("User-Agent", f"homelab-health/{__version__}")
                urlopen(req, timeout=10)
            else:  # webhook
                body = json.dumps(report).encode("utf-8")
                req = Request(url, data=body, method="POST")
                req.add_header("Content-Type", "application/json")
                req.add_header("User-Agent", f"homelab-health/{__version__}")
                urlopen(req, timeout=10)
        except Exception as e:
            reason = getattr(e, "reason", None) or str(e) or e.__class__.__name__
            print(f"push to {label} failed: {reason}", file=sys.stderr)
    # Record this run's non-PASS set for send=changes (after pushing).
    if state_name and (send == "changes" or any(t.get("send") == "changes" for t in targets)):
        _save_state(state_name, _bad_set(results))

HOST_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

def _read_source_text():
    """This file's own source text (sent to remote machines over ssh)."""
    try:
        with open(os.path.abspath(__file__)) as f:
            return f.read()
    except OSError:
        return ""

def check_hosts(cfg, config_path, host_names=None, local_only=False):
    """Run this file's source on other machines over ssh; nothing is installed there."""
    results = []
    hosts = cfg.get("hosts", {})
    if local_only or not hosts:
        return results, {}
    selected = [h for h in hosts if host_names is None or h in host_names]
    for name in selected:
        hcfg = hosts[name]
        ssh_target = hcfg.get("ssh", "")
        if not isinstance(ssh_target, str) or ssh_target.startswith("-"):
            results.append({"check": f"{name}:ssh", "status": FAIL,
                            "detail": f"{name}: unreachable (bad ssh target)", "host": name})
            continue
        sub_path = hcfg.get("config")
        raw = None
        try:
            if sub_path:
                base = os.path.dirname(os.path.abspath(config_path)) if config_path else os.getcwd()
                raw = load_config(os.path.join(base, sub_path))
            else:
                raw = load_config(None)
        except Exception as e:
            reason = getattr(e, "reason", None) or str(e) or e.__class__.__name__
            results.append({"check": f"{name}:config", "status": FAIL,
                            "detail": f"{name}: unreachable (bad config: {reason})", "host": name})
            continue
        # A host's own config may not contain 'hosts' or 'push'; refuse here
        # with the reason, not after sending it and getting "no JSON report".
        bad_key = next((k for k in ("hosts", "push") if k in (raw or {})), None)
        if bad_key:
            results.append({"check": f"{name}:config", "status": FAIL,
                            "detail": f"{name}: unreachable (host config must not contain "
                                      f"'{bad_key}'; remove it from {sub_path or 'the inline config'})",
                            "host": name})
            continue
        sub_cfg = raw
        try:
            payload = base64.b64encode(json.dumps(sub_cfg).encode("utf-8")).decode("ascii")
        except Exception as e:
            reason = str(e) or e.__class__.__name__
            results.append({"check": f"{name}:config", "status": FAIL,
                            "detail": f"{name}: unreachable (bad config: {reason})", "host": name})
            continue
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
               ssh_target, "python3", "-",
               "--config-b64", payload, "--json", "--no-push"]
        source = _read_source_text()
        if not source:
            source = "import sys\nsys.stderr.write('no source')\nsys.exit(2)\n"
        try:
            r = subprocess.run(cmd, input=source, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            results.append({"check": f"{name}:ssh", "status": FAIL,
                            "detail": f"{name}: unreachable (timeout)", "host": name})
            continue
        except (OSError, subprocess.SubprocessError) as e:
            results.append({"check": f"{name}:ssh", "status": FAIL,
                            "detail": f"{name}: unreachable ({e})", "host": name})
            continue
        try:
            report = json.loads(r.stdout)
            host_results = report["results"]
        except (ValueError, KeyError, TypeError):
            # Show ssh's own reason: its last stderr line, at most 160 chars.
            why = "no JSON report"
            err_lines = [ln for ln in (r.stderr or "").splitlines() if ln.strip()]
            if err_lines:
                why = err_lines[-1].strip()[:160]
            results.append({"check": f"{name}:ssh", "status": FAIL,
                            "detail": f"{name}: unreachable ({why})", "host": name})
            continue
        for res in host_results:
            res["host"] = name
            if not res["check"].startswith(f"{name}/"):
                res["check"] = f"{name}/{res['check']}"
        results.extend(host_results)
    return results, hosts

def main(argv=None):
    parser = argparse.ArgumentParser(prog="homelab-health", description="Infrastructure health checker")
    parser.add_argument("--config", "-c", default=None, help="Config file (YAML or JSON)")
    parser.add_argument("--json", action="store_true", dest="json_output", help="JSON output")
    parser.add_argument("--no-color", action="store_true", help="Disable color")
    parser.add_argument("--no-push", action="store_true", help="Skip push targets (test a config without sending)")
    parser.add_argument("--host", action="append", dest="host_names",
                        help="Run only these hosts (comma-separated or repeated); "
                             "add 'local' to include this machine; default: all")
    parser.add_argument("--local-only", action="store_true", help="Skip the hosts section (this machine only)")
    parser.add_argument("--version", action="version", version=f"homelab-health {__version__}")
    parser.add_argument("--check", action="append", dest="checks",
                        help="Run specific check(s); comma-separated or repeated "
                             "(disk,memory,systemd,containers,http)")
    parser.add_argument("--config-b64", dest="config_b64", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    _started = time.monotonic()

    if args.checks:
        valid = list(ALL_CHECKS.keys())
        flat = []
        for item in args.checks:
            for part in str(item).split(","):
                part = part.strip()
                if part:
                    flat.append(part)
        bad = sorted({p for p in flat if p not in valid})
        if bad:
            parser.error(f"invalid --check value(s): {', '.join(bad)} "
                         f"(valid: {', '.join(valid)})")
        seen = set()
        deduped = []
        for p in flat:
            if p not in seen:
                seen.add(p)
                deduped.append(p)
        args.checks = deduped or None

    if args.host_names:
        wanted = []
        for item in args.host_names:
            for part in str(item).split(","):
                part = part.strip()
                if part and part not in wanted:
                    wanted.append(part)
        # "--host server2" means ONLY server2: this machine is included
        # with "--host local" (or no --host at all).
        if "local" not in wanted:
            args.local_only = True
        wanted = [w for w in wanted if w != "local"] or None
        args.host_names = wanted
        only_hosts = True   # local checks skipped unless "local" was named
    else:
        only_hosts = False

    try:
        cfg = load_config(args.config)
    except Exception as e:
        print(f"Error loading config: {e}", file=sys.stderr)
        return EXIT_FAIL  # config errors exit 2

    # Config files hold push tokens: warn when others can read them.
    def _push_has_targets(push):
        """True when a push section or a host push list has at least one
        target. 'push: {targets: []}' holds no secrets, so it must not
        trigger the warning."""
        if not push:
            return False
        if isinstance(push, dict):
            return bool(push.get("targets"))
        return isinstance(push, list) and bool(push)
    if args.config and os.name != "nt" and (_push_has_targets(cfg.get("push"))
                        or any(_push_has_targets(h.get("push"))
                               for h in (cfg.get("hosts") or {}).values()
                               if isinstance(h, dict))):
        try:
            if os.stat(args.config).st_mode & 0o044:
                print(f"warning: {args.config} holds push tokens and is "
                      f"readable by other users; chmod 600 it", file=sys.stderr)
        except OSError:
            pass

    try:
        if only_hosts:
            # "--host" was given: this machine is skipped unless "local"
            # was named among them.
            results = []
            skipped = []
        else:
            results = run_all_checks(cfg, checks=args.checks)
            skipped = list(run_all_checks.skipped)
    except Exception as e:
        print(f"Error running checks: {e}", file=sys.stderr)
        return EXIT_FAIL

    if args.config_b64 is None:
        hosts_cfg = cfg.get("hosts", {})
        if only_hosts:
            # "--host" was given: run only the named hosts.
            host_results, hosts_cfg = check_hosts(cfg, args.config,
                                                  host_names=args.host_names,
                                                  local_only=False)
        elif args.local_only:
            host_results, hosts_cfg = [], hosts_cfg
        else:
            host_results, hosts_cfg = check_hosts(cfg, args.config,
                                                  host_names=args.host_names,
                                                  local_only=False)
        results = results + host_results

    if args.config_b64 is None:
        # This machine's results go to the top-level push; each host's to its own.
        local_names = set()
        for r in results:
            h = r.get("host")
            if h:
                local_names.add(h)
        pending_push = []
        pending_push.append((cfg.get("push"), [r for r in results if not r.get("host")]))
        for hname in sorted(local_names):
            hpush = (hosts_cfg.get(hname) or {}).get("push")
            if hpush:
                pending_push.append((hpush, [r for r in results if r.get("host") == hname]))
    else:
        pending_push = []

    exit_code = compute_exit_code(results)
    duration_ms = int(round((time.monotonic() - _started) * 1000))

    if args.json_output:
        print(format_json(results, skipped=skipped))
    else:
        use_color = not args.no_color and sys.stdout.isatty()
        print(format_report(results, use_color=use_color, skipped=skipped))

    # Push errors print after the report, never before it.
    for push_cfg, push_results_set in pending_push:
        sname = "local"
        if push_results_set and push_results_set[0].get("host"):
            sname = push_results_set[0]["host"]
        push_results(push_cfg, push_results_set, no_push=args.no_push,
                     duration_ms=duration_ms, state_name=sname)

    return exit_code

if __name__ == "__main__":
    sys.exit(main())
