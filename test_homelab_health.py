import io, json, os, sys, tempfile, unittest
from unittest.mock import patch, mock_open, MagicMock
import homelab_health as hh

def make_disk_usage(used, total):
    m = MagicMock()
    m.used, m.total, m.free = used, total, total - used
    return m

def make_meminfo(total, available):
    return mock_open(read_data=f"MemTotal:       {total} kB\nMemAvailable:   {available} kB\n")

class TestConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = hh.load_config(None)
        self.assertEqual(cfg["disk"]["warn_pct"], 80)
        self.assertIn("paths", cfg["disk"])

    def test_json_config(self):
        data = {"disk": {"warn_pct": 70, "paths": ["/home"]}, "http": {"endpoints": ["http://x"]}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            cfg = hh.load_config(path)
            self.assertEqual(cfg["disk"]["warn_pct"], 70)
            self.assertEqual(cfg["disk"]["paths"], ["/home"])
            self.assertEqual(cfg["http"]["endpoints"], ["http://x"])
        finally:
            os.unlink(path)


class TestDiskCheck(unittest.TestCase):
    @patch("shutil.disk_usage")
    def test_pass(self, mock_du):
        mock_du.return_value = make_disk_usage(30, 100)
        res = hh.check_disk({"paths": ["/"], "warn_pct": 80, "fail_pct": 90})
        self.assertEqual(res[0]["status"], hh.PASS)

    @patch("shutil.disk_usage")
    def test_warn(self, mock_du):
        mock_du.return_value = make_disk_usage(85, 100)
        res = hh.check_disk({"paths": ["/"], "warn_pct": 80, "fail_pct": 90})
        self.assertEqual(res[0]["status"], hh.WARN)

    @patch("shutil.disk_usage")
    def test_fail(self, mock_du):
        mock_du.return_value = make_disk_usage(95, 100)
        res = hh.check_disk({"paths": ["/"], "warn_pct": 80, "fail_pct": 90})
        self.assertEqual(res[0]["status"], hh.FAIL)

class TestMemoryCheck(unittest.TestCase):
    def test_pass(self):
        with patch("builtins.open", make_meminfo(10000, 8000)):
            res = hh.check_memory({"warn_pct": 75, "fail_pct": 90})
        self.assertEqual(res[0]["status"], hh.PASS)

    def test_warn(self):
        with patch("builtins.open", make_meminfo(10000, 2000)):
            res = hh.check_memory({"warn_pct": 75, "fail_pct": 90})
        self.assertEqual(res[0]["status"], hh.WARN)

    def test_fail(self):
        with patch("builtins.open", make_meminfo(10000, 500)):
            res = hh.check_memory({"warn_pct": 75, "fail_pct": 90})
        self.assertEqual(res[0]["status"], hh.FAIL)

class TestSystemdCheck(unittest.TestCase):
    @patch("homelab_health._systemd_present", return_value=True)
    @patch("subprocess.run")
    def test_failed_service(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=1, stdout="inactive\n", stderr="")
        res = hh.check_systemd({"services": ["nginx.service"]})
        self.assertEqual(res[0]["status"], hh.FAIL)
        self.assertIn("inactive", res[0]["detail"])

    @patch("homelab_health._systemd_present", return_value=True)
    @patch("subprocess.run")
    def test_healthy_service(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="active\n", stderr="")
        res = hh.check_systemd({"services": ["nginx.service"]})
        self.assertEqual(res[0]["status"], hh.PASS)

    @patch("homelab_health._systemd_present", return_value=False)
    def test_services_without_systemd_warns(self, _):
        res = hh.check_systemd({"services": ["ssh", "nginx"]})
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertIn("ssh, nginx", res[0]["detail"])

    @patch("homelab_health._systemd_present", return_value=True)
    @patch("subprocess.run")
    def test_no_services_lists_failed(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="bad.service loaded failed\n", stderr="")
        res = hh.check_systemd({"services": []})
        self.assertEqual(res[0]["status"], hh.FAIL)

    @patch("homelab_health._systemd_present", return_value=True)
    @patch("subprocess.run")
    def test_no_services_none_failed(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        res = hh.check_systemd({"services": []})
        self.assertEqual(res[0]["status"], hh.PASS)

class TestContainersCheck(unittest.TestCase):
    @patch("shutil.which", return_value="/usr/bin/docker")
    @patch("subprocess.run")
    def test_running(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="webapp\tUp 2 hours\n", stderr="")
        res = hh.check_containers({"names": ["webapp"], "runtime": "docker"})
        self.assertEqual(res[0]["status"], hh.PASS)

    @patch("shutil.which", return_value="/usr/bin/docker")
    @patch("subprocess.run")
    def test_stopped(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="webapp\tExited (1) 5 min ago\n", stderr="")
        res = hh.check_containers({"names": ["webapp"], "runtime": "docker"})
        self.assertEqual(res[0]["status"], hh.FAIL)

    @patch("shutil.which", return_value="/usr/bin/docker")
    @patch("subprocess.run")
    def test_unhealthy(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="webapp\tUp 2 hours (unhealthy)\n", stderr="")
        res = hh.check_containers({"names": ["webapp"], "runtime": "docker"})
        self.assertEqual(res[0]["status"], hh.FAIL)

    @patch("shutil.which", return_value="/usr/bin/docker")
    @patch("subprocess.run")
    def test_paused(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="webapp\tUp 2 hours (Paused)\n", stderr="")
        res = hh.check_containers({"names": ["webapp"], "runtime": "docker"})
        self.assertEqual(res[0]["status"], hh.FAIL)

    @patch("shutil.which", return_value="/usr/bin/docker")
    @patch("subprocess.run")
    def test_default_mode_all_running(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="webapp\tUp 2 hours\n", stderr="")
        res = hh.check_containers({"names": [], "runtime": "docker"})
        self.assertEqual(res[0]["status"], hh.PASS)

    @patch("shutil.which", return_value="/usr/bin/docker")
    @patch("subprocess.run")
    def test_default_mode_paused_detected(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="webapp\tUp 2 hours (Paused)\n", stderr="")
        res = hh.check_containers({"names": [], "runtime": "docker"})
        self.assertEqual(res[0]["status"], hh.FAIL)

    @patch("shutil.which", return_value="/usr/bin/docker")
    @patch("subprocess.run")
    def test_default_mode_starting_detected(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="webapp\tUp 2 hours (health: starting)\n", stderr="")
        res = hh.check_containers({"names": [], "runtime": "docker"})
        self.assertEqual(res[0]["status"], hh.WARN)

    @patch("shutil.which", return_value="/usr/bin/podman")
    @patch("subprocess.run")
    def test_podman_starting_status_warn(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout="webapp\tUp 2 minutes (starting)\n", stderr="")
        res = hh.check_containers({"names": ["webapp"], "runtime": "podman"})
        self.assertEqual(res[0]["status"], hh.WARN)

class TestHTTPCheck(unittest.TestCase):
    @patch("homelab_health.urlopen")
    def test_ok(self, mock_open_url):
        mock_resp = MagicMock()
        mock_resp.getcode.return_value = 200
        mock_open_url.return_value = mock_resp
        res = hh.check_http({"endpoints": ["http://example.com"], "timeout": 2, "warn_ms": 5000, "fail_ms": 10000})
        self.assertEqual(res[0]["status"], hh.PASS)

    @patch("homelab_health.urlopen", side_effect=Exception("timeout"))
    def test_unreachable(self, _):
        res = hh.check_http({"endpoints": ["http://dead.example"], "timeout": 1})
        self.assertEqual(res[0]["status"], hh.FAIL)

    @patch("homelab_health.urlopen", side_effect=hh.HTTPError("http://x", 503, "Service Unavailable", {}, None))
    def test_http_error(self, _):
        res = hh.check_http({"endpoints": ["http://x"], "timeout": 2})
        self.assertEqual(res[0]["status"], hh.FAIL)
        self.assertIn("HTTP 503", res[0]["detail"])

    @patch("homelab_health.time.monotonic", side_effect=[0.0, 3.0])
    @patch("homelab_health.urlopen")
    def test_warn_latency(self, mock_url, _):
        mock_url.return_value = MagicMock(getcode=MagicMock(return_value=200))
        res = hh.check_http({"endpoints": ["http://slow.example"], "warn_ms": 2000, "fail_ms": 5000})
        self.assertEqual(res[0]["status"], hh.WARN)

    @patch("homelab_health.time.monotonic", side_effect=[0.0, 6.0])
    @patch("homelab_health.urlopen")
    def test_fail_latency(self, mock_url, _):
        mock_url.return_value = MagicMock(getcode=MagicMock(return_value=200))
        res = hh.check_http({"endpoints": ["http://slow.example"], "warn_ms": 2000, "fail_ms": 5000})
        self.assertEqual(res[0]["status"], hh.FAIL)

class TestReportAndExit(unittest.TestCase):
    def test_exit_code_all_pass(self):
        results = [{"check": "a", "status": hh.PASS, "detail": "ok"}]
        self.assertEqual(hh.compute_exit_code(results), 0)

    def test_exit_code_warn(self):
        results = [{"check": "a", "status": hh.PASS, "detail": "ok"},
                    {"check": "b", "status": hh.WARN, "detail": "hmm"}]
        self.assertEqual(hh.compute_exit_code(results), 1)

    def test_exit_code_fail(self):
        results = [{"check": "a", "status": hh.FAIL, "detail": "bad"}]
        self.assertEqual(hh.compute_exit_code(results), 2)

    def test_format_report_no_color(self):
        results = [{"check": "disk:/", "status": hh.PASS, "detail": "30% used"}]
        report = hh.format_report(results, use_color=False)
        self.assertIn("PASS", report)
        self.assertIn("disk:/", report)

    def test_format_report_with_color(self):
        results = [{"check": "disk:/", "status": hh.PASS, "detail": "30% used"}]
        report = hh.format_report(results, use_color=True)
        self.assertIn("PASS", report)
        self.assertIn("\033[", report)

    def test_format_report_color_no_crash(self):
        results = [{"check": "a", "status": hh.PASS, "detail": "ok"},
                    {"check": "b", "status": hh.WARN, "detail": "hmm"},
                    {"check": "c", "status": hh.FAIL, "detail": "bad"}]
        report = hh.format_report(results, use_color=True)
        self.assertIn("PASS", report)
        self.assertIn("WARN", report)
        self.assertIn("FAIL", report)
        self.assertIn("Summary", report)

    def test_format_json_valid(self):
        results = [{"check": "x", "status": hh.FAIL, "detail": "down"}]
        j = json.loads(hh.format_json(results))
        self.assertEqual(j["exit_code"], 2)
        self.assertEqual(j["summary"]["FAIL"], 1)

class TestConfigErrors(unittest.TestCase):
    def test_missing_config_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            hh.load_config("/nonexistent/path/config.yaml")

    def test_unknown_section_raises(self):
        data = {"disk": {"warn_pct": 70}, "htp": {"endpoints": []}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_none_section_uses_defaults(self):
        # A section present but null keeps the tool's defaults for that
        # section's keys and still runs that check.
        data = {"disk": None}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            cfg = hh.load_config(path)
            self.assertEqual(cfg["disk"]["warn_pct"], 80)
        finally:
            os.unlink(path)

    def test_bad_config_section_type(self):
        data = {"disk": "not a dict"}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_bad_key_type_paths_string(self):
        data = {"disk": {"paths": "/data"}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_unknown_key_in_section(self):
        data = {"disk": {"path": "/", "warn_pct": 80}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_warn_pct_wrong_type(self):
        data = {"disk": {"warn_pct": "80", "paths": ["/"]}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_endpoint_missing_url(self):
        data = {"http": {"endpoints": [{"name": "test"}]}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_disk_paths_non_string_entry(self):
        data = {"disk": {"paths": [123]}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_systemd_services_non_string_entry(self):
        data = {"systemd": {"services": [42]}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_containers_names_non_string_entry(self):
        data = {"containers": {"names": [None]}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_http_endpoint_bad_type(self):
        data = {"http": {"endpoints": [123]}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_http_endpoint_empty_url(self):
        data = {"http": {"endpoints": [{"url": ""}]}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_warn_pct_greater_than_fail_pct(self):
        data = {"disk": {"warn_pct": 95, "fail_pct": 80}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_warn_ms_greater_than_fail_ms(self):
        data = {"http": {"warn_ms": 5000, "fail_ms": 2000}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_boolean_warn_pct_rejected(self):
        data = {"disk": {"warn_pct": True}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_boolean_fail_pct_rejected(self):
        data = {"memory": {"fail_pct": False}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

class TestMain(unittest.TestCase):
    @patch("homelab_health.run_all_checks", return_value=[{"check": "disk:/", "status": hh.PASS, "detail": "ok"}])
    def test_main_exit_0(self, _):
        with patch("sys.stdout", new_callable=io.StringIO):
            code = hh.main(["--no-color"])
        self.assertEqual(code, 0)

    @patch("homelab_health.run_all_checks", return_value=[{"check": "x", "status": hh.FAIL, "detail": "bad"}])
    def test_main_exit_2(self, mock_checks):
        out = io.StringIO()
        with patch("sys.stdout", out):
            code = hh.main(["--no-color", "--json"])
        self.assertEqual(code, 2)
        data = json.loads(out.getvalue())
        self.assertEqual(data["exit_code"], 2)

    def test_main_bad_config_exits_2(self):
        with patch("sys.stderr", new_callable=io.StringIO):
            code = hh.main(["--config", "/nonexistent/file.json"])
        self.assertEqual(code, 2)

    @patch("homelab_health.run_all_checks", return_value=[{"check": "x", "status": hh.PASS, "detail": "ok"}])
    def test_main_invalid_check_choice(self, _):
        with patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as cm:
                hh.main(["--check", "dsk"])
        self.assertEqual(cm.exception.code, 2)

    @patch("homelab_health.run_all_checks", return_value=[{"check": "disk:/", "status": hh.PASS, "detail": "ok"}])
    def test_main_valid_check_filter(self, mock_checks):
        with patch("sys.stdout", new_callable=io.StringIO):
            code = hh.main(["--no-color", "--check", "disk"])
        self.assertEqual(code, 0)
        mock_checks.assert_called_once()
        self.assertEqual(mock_checks.call_args[1]["checks"], ["disk"])

    def test_run_all_checks_filtering(self):
        cfg = {
            "disk": {"paths": ["/"], "warn_pct": 80, "fail_pct": 90},
            "memory": {"warn_pct": 75, "fail_pct": 90},
        }
        with patch("shutil.disk_usage", return_value=make_disk_usage(30, 100)):
            results = hh.run_all_checks(cfg, checks=["disk"])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["check"], "disk:/")

    def test_explicit_check_no_results_gives_warn(self):
        cfg = {"http": {"endpoints": []}}
        results = hh.run_all_checks(cfg, checks=["http"])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], hh.WARN)
        self.assertIn("nothing to check", results[0]["detail"])
        self.assertEqual(hh.compute_exit_code(results), 1)

if __name__ == "__main__":
    unittest.main()
