import io, os, tempfile, unittest, unittest.mock
import homelab_health as hh
from unittest.mock import MagicMock, patch


def write_json(data):
    """Write data to a temp .json file; caller deletes path."""
    import json
    f = tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False)
    json.dump(data, f)
    f.flush()
    f.close()
    return f.name


class TestPerEndpointThresholds(unittest.TestCase):
    """Regression: per-endpoint warn_ms/fail_ms must override section values."""

    @patch("homelab_health.urlopen")
    def test_endpoint_fail_ms_beats_section_pass(self, mock_open_url):
        mock_resp = MagicMock()
        mock_resp.getcode.return_value = 200
        mock_open_url.return_value = mock_resp
        with patch("homelab_health.time.monotonic", side_effect=[0.0, 0.604]):
            cfg = {"endpoints": [{"url": "http://slow-api", "warn_ms": 200, "fail_ms": 300}],
                   "warn_ms": 5000, "fail_ms": 10000, "timeout": 2}
            res = hh.check_http(cfg)
        self.assertEqual(res[0]["status"], hh.FAIL)

    @patch("homelab_health.urlopen")
    def test_string_endpoint_uses_section_values(self, mock_open_url):
        mock_resp = MagicMock()
        mock_resp.getcode.return_value = 200
        mock_open_url.return_value = mock_resp
        with patch("homelab_health.time.monotonic", side_effect=[0.0, 1.0]):
            cfg = {"endpoints": ["http://x"], "warn_ms": 500, "fail_ms": 2000, "timeout": 2}
            res = hh.check_http(cfg)
        self.assertEqual(res[0]["status"], hh.WARN)


class TestCheckArgParsing(unittest.TestCase):
    """Regression: --check accepts comma lists, rejects bad names, dedupes."""

    @patch("homelab_health.run_all_checks")
    def test_comma_list_accepted(self, mock_checks):
        mock_checks.return_value = [{"check": "disk:/", "status": hh.PASS, "detail": "ok"}]
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdout", out), patch("sys.stderr", err):
            code = hh.main(["--check", "disk,http", "--json"])
        self.assertIn(code, (hh.EXIT_OK, hh.EXIT_WARN))
        self.assertEqual(mock_checks.call_count, 1)

    @patch("homelab_health.run_all_checks")
    def test_duplicate_check_runs_once(self, mock_checks):
        mock_checks.return_value = [{"check": "disk:/", "status": hh.PASS, "detail": "ok"}]
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdout", out), patch("sys.stderr", err):
            hh.main(["--check", "disk,disk"])
        self.assertEqual(mock_checks.call_args[1].get("checks") or mock_checks.call_args[0][1],
                         ["disk"])

    def test_invalid_name_rejected(self):
        err = io.StringIO()
        with patch("sys.stderr", err):
            with self.assertRaises(SystemExit):
                hh.main(["--check", "disk,banana"])
        self.assertIn("banana", err.getvalue())


class TestEndpointValidation(unittest.TestCase):
    """Fix 1.2: endpoint keys are validated, named in the error."""

    def _reject(self, ep):
        path = write_json({"http": {"endpoints": [ep]}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_unknown_key_rejected(self):
        self._reject({"url": "http://x", "fial_ms": 300})

    def test_warn_above_fail_rejected(self):
        self._reject({"url": "http://x", "warn_ms": 900, "fail_ms": 300})

    def test_negative_fail_ms_rejected(self):
        self._reject({"url": "http://x", "fail_ms": -1})

    def test_bool_fail_ms_rejected(self):
        self._reject({"url": "http://x", "fail_ms": True})

    def test_valid_endpoint_accepted(self):
        path = write_json({"http": {"endpoints": [
            {"url": "http://x", "name": "api", "warn_ms": 500, "fail_ms": 2000,
             "expect_status": 200}]}})
        try:
            cfg = hh.load_config(path)
            self.assertEqual(cfg["http"]["endpoints"][0]["name"], "api")
        finally:
            os.unlink(path)

    def test_error_names_the_endpoint(self):
        path = write_json({"http": {"endpoints": [
            {"url": "http://ok", "warn_ms": 100, "fail_ms": 500},
            {"url": "http://bad", "fail_ms": -1}]}})
        try:
            with self.assertRaises(ValueError) as ctx:
                hh.load_config(path)
            self.assertIn("http endpoint 1", str(ctx.exception))
            self.assertIn("http://bad", str(ctx.exception))
        finally:
            os.unlink(path)


class TestThresholdSanity(unittest.TestCase):
    """Regression: impossible thresholds must be rejected."""

    def test_warn_pct_over_100_rejected(self):
        with self.assertRaises(ValueError):
            hh._validate_numeric_keys("disk", {"warn_pct": 150, "fail_pct": 200})

    def test_negative_ms_rejected(self):
        with self.assertRaises(ValueError):
            hh._validate_numeric_keys("http", {"warn_ms": -5})


    def test_config_with_only_disk_runs_only_disk(self):
        # With a config file, only the sections it contains run.
        path = write_json({"disk": {"paths": ["/"]}})
        try:
            cfg = hh.load_config(path)
            results = hh.run_all_checks(cfg)
            checks = {r["check"].split(":")[0] for r in results}
            self.assertEqual(checks, {"disk"})
        finally:
            os.unlink(path)

    def test_no_config_runs_the_default_four(self):
        # the no-config defaults are exactly disk, memory, systemd, containers
        cfg = hh.load_config(None)
        self.assertEqual(set(cfg) & set(hh.ALL_CHECKS),
                         {"disk", "memory", "systemd", "containers"})


if __name__ == "__main__":
    unittest.main()