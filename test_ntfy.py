import io, os, unittest
from unittest.mock import patch
from contextlib import redirect_stderr
import homelab_health as hh

NTFY = "https://ntfy.sh/example-topic"

FAIL_RESULTS = [{"check": "disk:/", "status": hh.FAIL, "detail": "disk full"}]
WARN_RESULTS = [{"check": "memory", "status": hh.WARN, "detail": "90% used"}]
PASS_RESULTS = [{"check": "disk:/", "status": hh.PASS, "detail": "ok"}]
MIXED = [{"check": "disk:/", "status": hh.FAIL, "detail": "x"},
         {"check": "memory", "status": hh.WARN, "detail": "y"},
         {"check": "cpu", "status": hh.PASS, "detail": "z"}]


class TestNtfyPush(unittest.TestCase):
    @patch("homelab_health.urlopen")
    def test_post_method_and_url(self, mock_open_url):
        push = {"targets": [{"type": "ntfy", "url": NTFY}]}
        hh.push_results(push, FAIL_RESULTS)
        req = mock_open_url.call_args[0][0]
        self.assertEqual(req.full_url, NTFY)
        self.assertEqual(req.get_method(), "POST")

    @patch("homelab_health.urlopen")
    def test_title_names_host_and_counts(self, mock_open_url):
        push = {"targets": [{"type": "ntfy", "url": NTFY}]}
        hh.push_results(push, MIXED)
        req = mock_open_url.call_args[0][0]
        title = req.get_header("Title")
        self.assertIn("1 FAIL", title)
        self.assertIn("1 WARN", title)
        self.assertNotIn("ntfy.sh", title)  # the topic never appears

    @patch("homelab_health.urlopen")
    def test_priority_high_on_fail(self, mock_open_url):
        push = {"targets": [{"type": "ntfy", "url": NTFY}]}
        hh.push_results(push, FAIL_RESULTS)
        req = mock_open_url.call_args[0][0]
        self.assertEqual(req.get_header("Priority"), "high")

    @patch("homelab_health.urlopen")
    def test_priority_default_on_warn_only(self, mock_open_url):
        push = {"targets": [{"type": "ntfy", "url": NTFY}]}
        hh.push_results(push, WARN_RESULTS)
        req = mock_open_url.call_args[0][0]
        self.assertEqual(req.get_header("Priority"), "default")

    @patch("homelab_health.urlopen")
    def test_tags_warning_on_fail(self, mock_open_url):
        push = {"targets": [{"type": "ntfy", "url": NTFY}]}
        hh.push_results(push, FAIL_RESULTS)
        req = mock_open_url.call_args[0][0]
        self.assertEqual(req.get_header("Tags"), "warning")

    @patch("homelab_health.urlopen")
    def test_no_bearer_without_token(self, mock_open_url):
        push = {"targets": [{"type": "ntfy", "url": NTFY}]}
        hh.push_results(push, FAIL_RESULTS)
        req = mock_open_url.call_args[0][0]
        self.assertIsNone(req.get_header("Authorization"))

    @patch("homelab_health.urlopen")
    def test_bearer_only_with_token(self, mock_open_url):
        push = {"targets": [{"type": "ntfy", "url": NTFY, "token": "sekrit"}]}
        hh.push_results(push, FAIL_RESULTS)
        req = mock_open_url.call_args[0][0]
        self.assertEqual(req.get_header("Authorization"), "Bearer sekrit")

    @patch("homelab_health.urlopen")
    def test_body_one_line_per_problem(self, mock_open_url):
        push = {"targets": [{"type": "ntfy", "url": NTFY}]}
        hh.push_results(push, MIXED)
        req = mock_open_url.call_args[0][0]
        body = req.data.decode("utf-8")
        lines = body.split("\n")
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("[FAIL]"))
        self.assertTrue(lines[1].startswith("[WARN]"))

    @patch("homelab_health.urlopen")
    def test_body_at_most_4096_bytes(self, mock_open_url):
        results = [{"check": f"disk:/very/long/{i}", "status": hh.FAIL,
                    "detail": "x" * 195} for i in range(100)]
        push = {"targets": [{"type": "ntfy", "url": NTFY}]}
        hh.push_results(push, results)
        req = mock_open_url.call_args[0][0]
        self.assertLessEqual(len(req.data), 4096)

    @patch("homelab_health.urlopen")
    def test_recovery_body_when_all_pass(self, mock_open_url):
        push = {"targets": [{"type": "ntfy", "url": NTFY}]}
        hh.push_results(push, PASS_RESULTS)
        req = mock_open_url.call_args[0][0]
        self.assertEqual(req.data.decode("utf-8"), "All checks pass again.")
        self.assertEqual(req.get_header("Tags"), "white_check_mark")

    @patch("homelab_health.urlopen")
    def test_failed_push_shows_host_never_token_or_url(self, mock_open_url):
        mock_open_url.side_effect = OSError("boom")
        push = {"targets": [{"type": "ntfy", "url": NTFY, "token": "sekrit"}]}
        err = io.StringIO()
        with redirect_stderr(err):
            hh.push_results(push, FAIL_RESULTS)
        text = err.getvalue()
        self.assertIn("ntfy", text)
        self.assertNotIn("sekrit", text)
        self.assertNotIn(NTFY, text)


if __name__ == "__main__":
    unittest.main()