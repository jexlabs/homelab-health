import io, json, os, tempfile, unittest
from unittest.mock import MagicMock, patch
import homelab_health as hh

def write_json(data, suffix=".json"):
    f = tempfile.NamedTemporaryFile(suffix=suffix, mode="w", delete=False)
    json.dump(data, f)
    f.flush()
    f.close()
    return f.name

GOOD_REPORT = json.dumps({
    "schema_version": 1,
    "results": [
        {"check": "disk:/", "status": "PASS", "detail": "/: 10% used"},
        {"check": "systemd:nginx", "status": "FAIL", "detail": "nginx: inactive"},
    ],
    "exit_code": 2,
    "summary": {"PASS": 1, "WARN": 0, "FAIL": 1},
})


def make_hosts_cfg(tmpdir):
    sub = os.path.join(tmpdir, "server2.yaml")
    with open(sub, "w") as f:
        f.write("disk:\n  paths: ['/']\n")
    return sub


class TestHostsValidation(unittest.TestCase):
    def test_bad_host_name_rejected(self):
        path = write_json({"hosts": {"bad name!": {"ssh": "user@x"}}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_ssh_starting_with_dash_rejected(self):
        path = write_json({"hosts": {"h1": {"ssh": "-oProxyCommand=evil"}}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_unknown_host_key_rejected(self):
        path = write_json({"hosts": {"h1": {"ssh": "user@x", "user": "root"}}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_valid_hosts_accepted(self):
        path = write_json({"hosts": {"h1": {"ssh": "user@host1", "config": "h1.yaml"}}})
        try:
            cfg = hh.load_config(path)
            self.assertIn("h1", cfg["hosts"])
        finally:
            os.unlink(path)

    def test_host_push_targets_validated(self):
        path = write_json({"hosts": {"h1": {"ssh": "user@h", "push": [{"type": "nope", "url": "https://x"}]}}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)


class TestHostsExecution(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg_path = os.path.join(self.tmp, "main.json")

    def _write_main(self, hosts):
        with open(self.cfg_path, "w") as f:
            json.dump({"hosts": hosts}, f)
        return self.cfg_path

    def _run(self, mock_run, stdout=GOOD_REPORT, rc=0, hosts=None, local_only=False):
        sub = os.path.join(self.tmp, "server2.json")
        with open(sub, "w") as f:
            json.dump({"disk": {"paths": ["/"]}}, f)
        path = self._write_main({"server2": {"ssh": "user@server2", "config": "server2.json"}})
        try:
            if mock_run:
                mock_run.return_value = MagicMock(returncode=rc, stdout=stdout, stderr="")
            with patch("sys.stdout", io.StringIO()), patch("sys.stderr", io.StringIO()):
                results, hosts_cfg = hh.check_hosts(
                    hh.load_config(path), path,
                    host_names=None, local_only=local_only)
            return results
        finally:
            os.unlink(path)

    @patch("subprocess.run")
    def test_exact_argv_and_stdin_source(self, mock_run):
        results = self._run(mock_run)
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[:9], ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                                   "user@server2", "python3", "-", "--config-b64"])
        self.assertIn("--config-b64", cmd)
        self.assertIn("--json", cmd)
        self.assertIn("--no-push", cmd)
        stdin = mock_run.call_args[1].get("input", "")
        self.assertIn("homelab-health", stdin)  # this file's own source went over stdin

    @patch("subprocess.run")
    def test_results_prefixed_with_host_name(self, mock_run):
        results = self._run(mock_run)
        names = [r["check"] for r in results]
        self.assertIn("server2/disk:/", names)
        self.assertTrue(all(r.get("host") == "server2" for r in results))

    @patch("subprocess.run")
    def test_ssh_timeout_is_fail(self, mock_run):
        import subprocess as sp
        mock_run.side_effect = sp.TimeoutExpired(cmd="ssh", timeout=60)
        results = self._run(mock_run)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], hh.FAIL)
        self.assertIn("timeout", results[0]["detail"])

    @patch("subprocess.run")
    def test_non_json_output_is_fail(self, mock_run):
        results = self._run(mock_run, stdout="not json at all")
        self.assertEqual(results[0]["status"], hh.FAIL)
        self.assertIn("unreachable", results[0]["detail"])

    @patch("subprocess.run")
    def test_local_only_skips_hosts(self, mock_run):
        results = self._run(mock_run, local_only=True)
        self.assertEqual(results, [])
        self.assertEqual(mock_run.call_count, 0)

    @patch("homelab_health.run_all_checks", return_value=[{"check": "disk:/", "status": hh.PASS, "detail": "ok"}])
    @patch("homelab_health.subprocess.run")
    def test_host_flag_means_only_those_hosts(self, mock_run, _):
        # "--host server2" checks ONLY server2, not this machine.
        sub = os.path.join(self.tmp, "server2.json")
        with open(sub, "w") as f:
            json.dump({"disk": {"paths": ["/"]}}, f)
        path = self._write_main({"server2": {"ssh": "user@server2", "config": "server2.json"}})
        try:
            out = io.StringIO()
            mock_run.return_value = MagicMock(returncode=0, stdout=GOOD_REPORT, stderr="")
            with patch("sys.stdout", out), patch("sys.stderr", io.StringIO()):
                hh.main(["--config", path, "--host", "server2", "--no-color", "--no-push"])
            self.assertEqual(mock_run.call_count, 1)
            self.assertIn("server2/disk:/", out.getvalue())
        finally:
            os.unlink(path)
            os.unlink(sub)

    @patch("homelab_health.run_all_checks", return_value=[{"check": "disk:/", "status": hh.PASS, "detail": "ok"}])
    @patch("subprocess.run")
    def test_host_local_includes_this_machine(self, mock_run, _):
        # "--host local,server2" checks this machine AND server2.
        sub = os.path.join(self.tmp, "server2.json")
        with open(sub, "w") as f:
            json.dump({"disk": {"paths": ["/"]}}, f)
        path = self._write_main({"server2": {"ssh": "user@server2", "config": "server2.json"}})
        try:
            out = io.StringIO()
            mock_run.return_value = MagicMock(returncode=0, stdout=GOOD_REPORT, stderr="")
            with patch("sys.stdout", out), patch("sys.stderr", io.StringIO()):
                hh.main(["--config", path, "--host", "local,server2", "--no-color", "--no-push"])
            self.assertEqual(mock_run.call_count, 1)
            self.assertIn("disk:/", out.getvalue())      # this machine's own result
            self.assertIn("server2/disk:/", out.getvalue())
        finally:
            os.unlink(path)

    @patch("subprocess.run")
    def test_host_selection(self, mock_run):
        sub = os.path.join(self.tmp, "server2.json")
        with open(sub, "w") as f:
            json.dump({"disk": {"paths": ["/"]}}, f)
        path = self._write_main({
            "server2": {"ssh": "user@server2", "config": "server2.json"},
            "server3": {"ssh": "user@server3", "config": "server2.json"}})
        try:
            mock_run.return_value = MagicMock(returncode=0, stdout=GOOD_REPORT, stderr="")
            results, _ = hh.check_hosts(hh.load_config(path), path, host_names=["server3"])
            self.assertTrue(all(r.get("host") == "server3" for r in results))
            self.assertEqual(mock_run.call_count, 1)
        finally:
            os.unlink(path)

    @patch("subprocess.run")
    def test_host_name_cannot_inject_options(self, mock_run):
        # a host name may only be [A-Za-z0-9_-], so it can never start with '-'
        path = self._write_main({"_evil": {"ssh": "user@x"}})   # valid name: accepted
        try:
            cfg = hh.load_config(path)
            self.assertIn("_evil", cfg["hosts"])
        finally:
            os.unlink(path)
        path = self._write_main({"evil name": {"ssh": "user@x"}})  # space: rejected
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    @patch("subprocess.run")
    def test_host_config_may_not_contain_hosts(self, mock_run):
        sub = os.path.join(self.tmp, "chain.json")
        with open(sub, "w") as f:
            json.dump({"hosts": {"deep": {"ssh": "u@h"}}, "disk": {}}, f)
        path = self._write_main({"h1": {"ssh": "user@h", "config": "chain.json"}})
        try:
            mock_run.return_value = MagicMock(returncode=0, stdout=GOOD_REPORT, stderr="")
            results, _ = hh.check_hosts(hh.load_config(path), path)
            # refused with the reason, before anything is sent
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["status"], hh.FAIL)
            self.assertIn("'hosts'", results[0]["detail"])
            self.assertEqual(results[0]["check"], "h1:config")
            mock_run.assert_not_called()
        finally:
            os.unlink(path)

    @patch("subprocess.run")
    def test_host_config_may_not_contain_push(self, mock_run):
        sub = os.path.join(self.tmp, "chain.json")
        with open(sub, "w") as f:
            json.dump({"push": {"targets": []}, "disk": {}}, f)
        path = self._write_main({"h1": {"ssh": "user@h", "config": "chain.json"}})
        try:
            results, _ = hh.check_hosts(hh.load_config(path), path)
            self.assertIn("'push'", results[0]["detail"])
            mock_run.assert_not_called()
        finally:
            os.unlink(path)

    @patch("subprocess.run")
    def test_unreachable_shows_ssh_reason(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=255, stdout="", stderr="ssh: connect to host deadbox port 22: No route to host\n")
        path = self._write_main({"deadbox": {"ssh": "user@deadbox"}})
        try:
            results, _ = hh.check_hosts(hh.load_config(path), path)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["status"], hh.FAIL)
            self.assertEqual(results[0]["check"], "deadbox:ssh")
            self.assertIn("No route to host", results[0]["detail"])
        finally:
            os.unlink(path)

    @patch("subprocess.run")
    def test_unreachable_reason_limited_to_160(self, mock_run):
        mock_run.return_value = MagicMock(returncode=255, stdout="", stderr="x" * 500 + "\n")
        path = self._write_main({"deadbox": {"ssh": "user@deadbox"}})
        try:
            results, _ = hh.check_hosts(hh.load_config(path), path)
            self.assertIn("x" * 160, results[0]["detail"])
            self.assertNotIn("x" * 161, results[0]["detail"])
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()