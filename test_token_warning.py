import io, json, os, stat, sys, tempfile, unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout
import homelab_health as hh

NTFY_TARGET = {"type": "ntfy", "url": "https://ntfy.sh/t", "token": "sekrit"}


class TestTokenWarning(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write_cfg(self, cfg, mode):
        path = os.path.join(self.tmp.name, "config.json")
        with open(path, "w") as f:
            json.dump(cfg, f)
        os.chmod(path, mode)
        return path

    def run_main(self, path):
        """main() with no checks and no push side effects; returns exit code
        plus what it printed on stderr and stdout."""
        out, err = io.StringIO(), io.StringIO()
        argv = ["homelab-health", "--config", path, "--no-color", "--no-push"]
        with patch.object(sys, "argv", argv):
            with patch("homelab_health.run_all_checks",
                       return_value=[{"check": "x", "status": hh.PASS, "detail": "ok"}]):
                with patch("homelab_health.urlopen") as mock_url:
                    with redirect_stdout(out), redirect_stderr(err):
                        code = hh.main()
        return code, out.getvalue(), err.getvalue()

    def test_readable_config_with_target_warns(self):
        path = self.write_cfg({"push": {"send": "always", "targets": [NTFY_TARGET]}}, 0o644)
        code, out, err = self.run_main(path)
        self.assertIn("chmod 600", err)
        self.assertIn("push tokens", err)

    def test_tight_config_does_not_warn(self):
        path = self.write_cfg({"push": {"send": "always", "targets": [NTFY_TARGET]}}, 0o600)
        code, out, err = self.run_main(path)
        self.assertNotIn("chmod 600", err)

    def test_empty_targets_does_not_warn(self):
        path = self.write_cfg({"push": {"send": "changes", "targets": []}}, 0o644)
        code, out, err = self.run_main(path)
        self.assertNotIn("chmod 600", err)

    def test_exit_code_unchanged_by_warning(self):
        path = self.write_cfg({"push": {"send": "always", "targets": [NTFY_TARGET]}}, 0o644)
        code, out, err = self.run_main(path)
        self.assertEqual(code, 0)

    def test_readable_host_push_target_warns(self):
        path = self.write_cfg({"hosts": {"rig02": {"ssh": "rig02",
                                                   "push": {"targets": [NTFY_TARGET]}}}}, 0o644)
        code, out, err = self.run_main(path)
        self.assertIn("chmod 600", err)

    def test_readable_config_without_push_does_not_warn(self):
        path = self.write_cfg({"disk": {"paths": ["/"]}}, 0o644)
        code, out, err = self.run_main(path)
        self.assertNotIn("chmod 600", err)


if __name__ == "__main__":
    unittest.main()