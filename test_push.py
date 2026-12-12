import io, os, unittest
from unittest.mock import patch
import homelab_health as hh

def write_json(data):
    import json, tempfile
    f = tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False)
    json.dump(data, f)
    f.flush()
    f.close()
    return f.name


class TestPushValidation(unittest.TestCase):
    def test_push_not_a_check(self):
        cfg = hh.load_config(None)
        self.assertNotIn("push", hh.ALL_CHECKS)
        self.assertNotIn("push", hh.run_all_checks(cfg))

    def test_unknown_push_key_rejected(self):
        self._reject({"send": "always", "targets": [], "extra": 1})

    def test_bad_send_value_rejected(self):
        self._reject({"send": "sometimes"})

    def test_old_on_key_rejected(self):
        # The key is 'send'; YAML's reading of 'on' as true is why.
        self._reject({"on": "always", "targets": []})

    def test_warn_is_down_must_be_bool(self):
        self._reject({"warn_is_down": "yes"})

    def test_bad_target_type_rejected(self):
        self._reject({"targets": [{"type": "slack", "url": "https://x"}]})

    def test_target_url_must_be_http(self):
        self._reject({"targets": [{"type": "webhook", "url": "ftp://x"}]})

    def test_target_unknown_key_rejected(self):
        self._reject({"targets": [{"type": "webhook", "url": "https://x", "method": "PUT"}]})

    def test_valid_push_accepted(self):
        path = write_json({"push": {"send": "problems", "warn_is_down": True,
                                    "targets": [{"type": "webhook", "url": "https://hook.example/x"}]}})
        try:
            cfg = hh.load_config(path)
            self.assertEqual(cfg["push"]["send"], "problems")
        finally:
            os.unlink(path)

    def _reject(self, push):
        path = write_json({"push": push})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)


class TestPushSending(unittest.TestCase):
    @patch("homelab_health.urlopen")
    def test_kuma_get_with_encoded_msg(self, mock_open_url):
        results = [{"check": "disk:/", "status": hh.FAIL, "detail": "x"}]
        push = {"targets": [{"type": "uptime-kuma", "url": "https://kuma.example/api/push/TOKEN"}]}
        hh.push_results(push, results)
        req = mock_open_url.call_args[0][0]
        self.assertTrue(req.full_url.startswith("https://kuma.example/"))
        self.assertIn("status=down", req.full_url)
        self.assertIn("msg=", req.full_url)
        self.assertIn("&ping=", req.full_url)

    @patch("homelab_health.urlopen")
    def test_kuma_pasted_whole_url_status_msg_ping_dropped(self, mock_open_url):
        # Exactly what Kuma shows when you copy the push address.
        pasted = "https://kuma.example/api/push/TOKEN?status=up&msg=OK&ping="
        results = [{"check": "disk:/", "status": hh.FAIL, "detail": "x"}]
        push = {"targets": [{"type": "uptime-kuma", "url": pasted}]}
        hh.push_results(push, results, duration_ms=1234)
        req = mock_open_url.call_args[0][0]
        from urllib.parse import urlsplit, parse_qsl
        q = dict(parse_qsl(urlsplit(req.full_url).query, keep_blank_values=True))
        self.assertEqual(q["status"], "down")   # ours wins, not the pasted "up"
        self.assertIn("ping", q)
        self.assertEqual(q["msg"], "1 FAIL: disk:/")  # ours, not the pasted "OK"

    @patch("homelab_health.urlopen")
    def test_kuma_keeps_other_query_params(self, mock_open_url):
        pasted = "https://kuma.example/api/push/TOKEN?token=abc&status=up&msg=OK&ping="
        results = [{"check": "x", "status": hh.PASS, "detail": "x"}]
        push = {"targets": [{"type": "uptime-kuma", "url": pasted}]}
        hh.push_results(push, results, duration_ms=0)
        req = mock_open_url.call_args[0][0]
        from urllib.parse import parse_qsl, urlsplit
        q = dict(parse_qsl(urlsplit(req.full_url).query, keep_blank_values=True))
        self.assertEqual(q["token"], "abc")
        self.assertEqual(q["status"], "up")

    @patch("homelab_health.urlopen")
    def test_kuma_ping_is_real_duration(self, mock_open_url):
        results = [{"check": "x", "status": hh.PASS, "detail": "x"}]
        push = {"targets": [{"type": "uptime-kuma", "url": "https://kuma.example/api/push/T"}]}
        hh.push_results(push, results, duration_ms=4567)
        req = mock_open_url.call_args[0][0]
        from urllib.parse import parse_qsl, urlsplit
        q = dict(parse_qsl(urlsplit(req.full_url).query, keep_blank_values=True))
        self.assertEqual(q["ping"], "4567")

    @patch("homelab_health.urlopen")
    def test_healthchecks_fail_goes_to_fail_url(self, mock_open_url):
        results = [{"check": "x", "status": hh.FAIL, "detail": "x"}]
        push = {"targets": [{"type": "healthchecks", "url": "https://hc-ping.com/UUID"}]}
        hh.push_results(push, results)
        req = mock_open_url.call_args[0][0]
        self.assertEqual(req.full_url, "https://hc-ping.com/UUID/fail")
        self.assertEqual(req.get_method(), "POST")

    @patch("homelab_health.urlopen")
    def test_healthchecks_up_posts_report(self, mock_open_url):
        results = [{"check": "x", "status": hh.PASS, "detail": "x"}]
        push = {"targets": [{"type": "healthchecks", "url": "https://hc-ping.com/UUID"}]}
        hh.push_results(push, results)
        req = mock_open_url.call_args[0][0]
        self.assertEqual(req.full_url, "https://hc-ping.com/UUID")
        self.assertEqual(req.get_method(), "POST")

    @patch("homelab_health.urlopen")
    def test_webhook_posts_json(self, mock_open_url):
        results = [{"check": "x", "status": hh.PASS, "detail": "x"}]
        push = {"targets": [{"type": "webhook", "url": "https://example/hook"}]}
        hh.push_results(push, results)
        req = mock_open_url.call_args[0][0]
        self.assertEqual(req.get_header("Content-type"), "application/json")
        self.assertIn(b'"schema_version"', req.data)

    @patch("homelab_health.urlopen")
    def test_on_problems_skips_when_healthy(self, mock_open_url):
        results = [{"check": "x", "status": hh.PASS, "detail": "x"}]
        push = {"send": "problems", "targets": [{"type": "webhook", "url": "https://example/hook"}]}
        hh.push_results(push, results)
        self.assertEqual(mock_open_url.call_count, 0)

    @patch("homelab_health.urlopen")
    def test_warn_is_down(self, mock_open_url):
        results = [{"check": "x", "status": hh.WARN, "detail": "x"}]
        push = {"send": "problems", "warn_is_down": True,
                "targets": [{"type": "webhook", "url": "https://example/hook"}]}
        hh.push_results(push, results)
        self.assertEqual(mock_open_url.call_count, 1)

    def test_no_push_skips(self):
        push = {"targets": [{"type": "webhook", "url": "https://example/hook"}]}
        with patch("homelab_health.urlopen") as mock_open_url:
            hh.push_results(push, [{"check": "x", "status": hh.PASS, "detail": "x"}], no_push=True)
        self.assertEqual(mock_open_url.call_count, 0)

    @patch("homelab_health.urlopen", side_effect=Exception("boom"))
    def test_failed_push_prints_label_without_token(self, _):
        err = io.StringIO()
        push = {"targets": [{"type": "uptime-kuma", "url": "https://kuma.example/api/push/SECRETTOKEN"}]}
        with patch("sys.stderr", err):
            hh.push_results(push, [{"check": "x", "status": hh.PASS, "detail": "x"}])
        text = err.getvalue()
        self.assertIn("push to uptime-kuma (kuma.example) failed", text)
        self.assertNotIn("SECRETTOKEN", text)

    @patch("homelab_health.run_all_checks", return_value=[{"check": "x", "status": hh.PASS, "detail": "x"}])
    @patch("homelab_health.urlopen")
    def test_main_no_push_flag_and_url_never_printed(self, mock_open_url, _):
        out = io.StringIO()
        push = {"targets": [{"type": "webhook", "url": "https://example/hook"}]}
        path = write_json({"push": push})
        try:
            with patch("sys.stdout", out):
                code = hh.main(["--config", path, "--no-push", "--no-color"])
            self.assertEqual(code, hh.EXIT_OK)
            self.assertEqual(mock_open_url.call_count, 0)
            self.assertNotIn("example/hook", out.getvalue())
        finally:
            os.unlink(path)


    def test_example_configs_load(self):
        import json
        here = os.path.dirname(os.path.abspath(__file__))
        # JSON examples must always load.
        cfg = hh.load_config(os.path.join(here, "examples", "config.example.json"))
        self.assertNotIn("push", cfg)   # example has no push targets
        self.assertEqual(cfg["disk"]["warn_pct"], 80)
        cfg = hh.load_config(os.path.join(here, "examples", "config.full.json"))
        self.assertEqual(cfg["push"]["send"], "always")
        # YAML example loads only when PyYAML is installed.
        if not hh.HAS_YAML:
            self.skipTest("PyYAML not installed")
        cfg = hh.load_config(os.path.join(here, "examples", "config.example.yaml"))
        self.assertEqual(cfg["disk"]["warn_pct"], 80)


if __name__ == "__main__":
    unittest.main()