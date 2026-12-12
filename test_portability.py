import io, json, os, sys, tempfile, unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout
import homelab_health as hh

PASS = [{"check": "disk:/", "status": hh.PASS, "detail": "ok"}]


class TestMemorySkip(unittest.TestCase):
    def test_missing_meminfo_skips(self):
        with patch("homelab_health.MEMINFO", "/nonexistent/meminfo"):
            res = hh.check_memory({"warn_pct": 75, "fail_pct": 90})
        self.assertEqual(len(res), 1)
        self.assertIn("_skip", res[0])
        self.assertEqual(res[0]["_skip"], "memory")
        self.assertIn("/proc/meminfo", res[0]["_reason"])

    def test_existing_but_unparseable_still_fails(self):
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False)
        f.write("not meminfo at all\n")
        f.close()
        self.addCleanup(os.unlink, f.name)
        with patch("homelab_health.MEMINFO", f.name):
            res = hh.check_memory({"warn_pct": 75, "fail_pct": 90})
        self.assertEqual(res[0]["status"], hh.FAIL)

    def test_skipped_check_not_in_results_exit_0(self):
        cfg = {"memory": {"warn_pct": 75, "fail_pct": 90}}
        with patch("homelab_health.MEMINFO", "/nonexistent/meminfo"):
            results = hh.run_all_checks(cfg)
        self.assertEqual(results, [])
        self.assertEqual(hh.run_all_checks.skipped,
                         [{"check": "memory", "reason": "needs Linux /proc/meminfo"}])
        self.assertEqual(hh.compute_exit_code(results), 0)

    def test_text_report_lists_skips(self):
        report = hh.format_report(PASS, use_color=False,
                                  skipped=[{"check": "memory", "reason": "needs Linux /proc/meminfo"},
                                           {"check": "systemd", "reason": "no systemd"}])
        self.assertIn("Skipped (not available here): memory (needs Linux /proc/meminfo), systemd (no systemd)", report)

    def test_no_line_when_nothing_skipped(self):
        report = hh.format_report(PASS, use_color=False)
        self.assertNotIn("Skipped", report)

    def test_json_always_has_skipped_key(self):
        data = json.loads(hh.format_json(PASS))
        self.assertEqual(data["skipped"], [])
        data = json.loads(hh.format_json(PASS, skipped=[{"check": "memory", "reason": "r"}]))
        self.assertEqual(data["skipped"], [{"check": "memory", "reason": "r"}])


class TestSystemdSkip(unittest.TestCase):
    def test_default_skipped_when_no_systemctl(self):
        with patch("shutil.which", return_value=None):
            res = hh.check_systemd({"services": []})
        self.assertIn("_skip", res[0])
        self.assertEqual(res[0]["_reason"], "no systemd")

    def test_default_skipped_when_not_init(self):
        # systemctl exists (a container can have it) but systemd is not running.
        with patch("shutil.which", return_value="/usr/bin/systemctl"), \
             patch("os.path.isdir", return_value=False):
            res = hh.check_systemd({"services": []})
        self.assertIn("_skip", res[0])
        self.assertEqual(res[0]["_reason"], "no systemd")


class TestNoUname(unittest.TestCase):
    def test_json_and_push_work_without_uname(self):
        real = hh.os.uname
        try:
            del hh.os.uname
            out = io.StringIO()
            with patch("platform.node", return_value="somemachine"):
                data = json.loads(hh.format_json(PASS))
            self.assertEqual(data["host"], "somemachine")
            from unittest.mock import Mock
            mock_url = Mock()
            with patch("homelab_health.urlopen", mock_url), \
                 patch("platform.node", return_value="somemachine"):
                hh.push_results({"targets": [{"type": "ntfy", "url": "https://ntfy.sh/t"}]}, PASS)
            req = mock_url.call_args[0][0]
            self.assertIn("somemachine", req.get_header("Title"))
        finally:
            hh.os.uname = real


class TestTokenWarningOnWindows(unittest.TestCase):
    def test_no_token_warning_on_nt(self):
        cfg_data = {"push": {"targets": [{"type": "ntfy", "url": "https://ntfy.sh/t", "token": "x"}]}}
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False)
        json.dump(cfg_data, f)
        f.close()
        self.addCleanup(os.unlink, f.name)
        os.chmod(f.name, 0o644)
        with patch("homelab_health.run_all_checks", return_value=PASS), \
             patch("os.name", "nt"):
            err = io.StringIO()
            with redirect_stderr(err), redirect_stdout(io.StringIO()):
                code = hh.main(["--config", f.name, "--no-color", "--no-push"])
        self.assertEqual(code, 0)
        self.assertNotIn("chmod 600", err.getvalue())


class TestEverythingSkipped(unittest.TestCase):
    def test_all_skipped_exit_0_no_traceback(self):
        cfg = {"memory": {"warn_pct": 75, "fail_pct": 90},
               "systemd": {"services": []}}
        with patch("homelab_health.MEMINFO", "/nonexistent/meminfo"), \
             patch("shutil.which", return_value=None):
            results = hh.run_all_checks(cfg)
            skipped = list(hh.run_all_checks.skipped)
        self.assertEqual(results, [])
        self.assertEqual(len(skipped), 2)
        self.assertEqual(hh.compute_exit_code(results), 0)


if __name__ == "__main__":
    unittest.main()