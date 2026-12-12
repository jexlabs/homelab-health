import json, os, tempfile, unittest
from unittest.mock import patch
import homelab_health as hh

FAIL = [{"check": "disk:/", "status": hh.FAIL, "detail": "x"}]
PASS = [{"check": "disk:/", "status": hh.PASS, "detail": "ok"}]


def state_files(state_home):
    d = os.path.join(state_home, "homelab-health")
    if not os.path.isdir(d):
        return []
    return sorted(os.listdir(d))


class SendChangesTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_home = os.path.join(self.tmp.name, "state")

    def run_push(self, results, push, state="local"):
        import homelab_health
        with patch.object(homelab_health, "_state_dir",
                          return_value=os.path.join(self.state_home, "homelab-health")):
            pass
        orig = homelab_health._state_dir
        def fake_state_dir():
            d = os.path.join(self.state_home, "homelab-health")
            os.makedirs(d, exist_ok=True)
            return d
        with patch.object(homelab_health, "_state_dir", fake_state_dir):
            homelab_health.push_results(push, results, state_name=state)


class TestSendChangesBehaviour(SendChangesTestCase):
    CHANGES = {"send": "changes",
               "targets": [{"type": "ntfy", "url": "https://ntfy.sh/t"}]}

    @patch("homelab_health.urlopen")
    def test_first_run_with_fail_sends(self, mock_url):
        self.run_push(FAIL, self.CHANGES)
        self.assertEqual(mock_url.call_count, 1)

    @patch("homelab_health.urlopen")
    def test_same_result_again_sends_nothing(self, mock_url):
        self.run_push(FAIL, self.CHANGES)
        mock_url.reset_mock()
        self.run_push(FAIL, self.CHANGES)
        self.assertEqual(mock_url.call_count, 0)

    @patch("homelab_health.urlopen")
    def test_new_fail_sends(self, mock_url):
        self.run_push(FAIL, self.CHANGES)
        mock_url.reset_mock()
        new_fail = [FAIL[0], {"check": "memory", "status": hh.FAIL, "detail": "y"}]
        self.run_push(new_fail, self.CHANGES)
        self.assertEqual(mock_url.call_count, 1)

    @patch("homelab_health.urlopen")
    def test_all_pass_again_sends_recovery(self, mock_url):
        self.run_push(FAIL, self.CHANGES)
        mock_url.reset_mock()
        self.run_push(PASS, self.CHANGES)
        self.assertEqual(mock_url.call_count, 1)
        req = mock_url.call_args[0][0]
        self.assertEqual(req.data.decode("utf-8"), "All checks pass again.")

    @patch("homelab_health.urlopen")
    def test_first_run_all_pass_sends_nothing(self, mock_url):
        self.run_push(PASS, self.CHANGES)
        self.assertEqual(mock_url.call_count, 0)

    def test_broken_state_file_counts_as_first_run(self):
        import homelab_health
        d = os.path.join(self.state_home, "homelab-health")
        os.makedirs(d)
        with open(os.path.join(d, "last-local.json"), "w") as f:
            f.write("{not json")
        with patch.object(homelab_health, "_state_dir",
                          lambda: os.path.join(self.state_home, "homelab-health")):
            self.assertIsNone(homelab_health._load_state("local"))

    def test_state_file_written_and_no_tmp_left(self):
        import homelab_health
        fake_dir = os.path.join(self.state_home, "homelab-health")
        os.makedirs(fake_dir, exist_ok=True)
        with patch.object(homelab_health, "_state_dir", lambda: fake_dir):
            hh._save_state("local", [("disk:/", "FAIL")])
        files = state_files(self.state_home)
        self.assertEqual(files, ["last-local.json"])
        with open(os.path.join(fake_dir, "last-local.json")) as f:
            self.assertEqual(json.load(f), [["disk:/", "FAIL"]])

    @patch("homelab_health.urlopen")
    def test_per_target_changes_under_push_always(self, mock_url):
        push = {"send": "always",
                "targets": [{"type": "ntfy", "url": "https://ntfy.sh/t",
                             "send": "changes"}]}
        self.run_push(FAIL, push)
        self.assertEqual(mock_url.call_count, 1)
        mock_url.reset_mock()
        self.run_push(FAIL, push)
        self.assertEqual(mock_url.call_count, 0)

    @patch("homelab_health.urlopen")
    def test_per_target_always_under_push_changes(self, mock_url):
        push = {"send": "changes",
                "targets": [{"type": "ntfy", "url": "https://ntfy.sh/t",
                             "send": "always"}]}
        self.run_push(FAIL, push)
        self.assertEqual(mock_url.call_count, 1)
        mock_url.reset_mock()
        self.run_push(FAIL, push)
        self.assertEqual(mock_url.call_count, 1)  # always sends

    @patch("homelab_health.urlopen")
    def test_one_state_file_per_host(self, mock_url):
        self.run_push(FAIL, self.CHANGES, state="local")
        self.run_push(FAIL, self.CHANGES, state="rig02")
        self.assertEqual(state_files(self.state_home),
                         ["last-local.json", "last-rig02.json"])

    @patch("homelab_health.urlopen")
    def test_unwritable_state_dir_no_crash_no_exit_change(self, mock_url):
        import homelab_health
        bad_dir = os.path.join(self.tmp.name, "nope")
        with open(bad_dir, "w") as f:
            f.write("i am a file, not a dir")
        with patch.object(homelab_health, "_state_dir", lambda: bad_dir):
            # must not raise; must not change the exit code
            self.assertEqual(hh.compute_exit_code(FAIL), hh.EXIT_FAIL)
            hh.push_results(self.CHANGES, FAIL, state_name="local")
        self.assertEqual(mock_url.call_count, 1)  # push still happened


if __name__ == "__main__":
    unittest.main()