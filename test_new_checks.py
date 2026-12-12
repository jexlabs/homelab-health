import datetime, io, json, os, stat, tempfile, time, unittest
from unittest.mock import MagicMock, patch
import homelab_health as hh

def write_json(data):
    f = tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False)
    json.dump(data, f)
    f.flush()
    f.close()
    return f.name


class TestFilesCheck(unittest.TestCase):
    def test_missing_path_fails(self):
        with patch("os.stat", side_effect=OSError(2, "No such file or directory")):
            res = hh.check_files({"watch": [{"path": "/mnt/nope", "max_age_hours": 26}]})
        self.assertEqual(res[0]["status"], hh.FAIL)
        self.assertIn("missing", res[0]["detail"])

    def test_fresh_file_passes(self):
        fake = MagicMock()
        fake.st_mtime = time.time() - 60
        fake.st_size = 100
        with patch("os.stat", return_value=fake), \
             patch("os.path.isfile", return_value=True):
            res = hh.check_files({"watch": [{"path": "/mnt/backup/nightly.tar.zst", "max_age_hours": 26}]})
        self.assertEqual(res[0]["status"], hh.PASS)
        self.assertIn("newest file", res[0]["detail"])

    def test_stale_file_fails(self):
        stale = time.time() - 3 * 3600
        fake = MagicMock()
        fake.st_mtime = stale
        fake.st_size = 100
        with patch("os.stat", return_value=fake), \
             patch("os.path.isfile", return_value=True):
            res = hh.check_files({"watch": [{"path": "/mnt/backup/nightly.tar.zst", "max_age_hours": 2}]})
        self.assertEqual(res[0]["status"], hh.FAIL)

    def test_folder_with_small_newest_fails_on_min_bytes(self):
        from contextlib import contextmanager
        entry = MagicMock()
        entry.is_file.return_value = True
        entry.is_dir.return_value = False
        entry.path = "/mnt/backup/nightly/small.tar"
        entry.stat.return_value.st_size = 10  # smaller than min_bytes -> FAIL
        entry.stat.return_value.st_mtime = time.time() - 60
        entry.stat.return_value.st_mode = 0o100644  # regular file

        @contextmanager
        def fake_scandir(path):
            yield [entry]

        dir_st = MagicMock(st_mode=stat.S_IFDIR | 0o755, st_mtime=time.time() - 60, st_size=4096)
        with patch("os.stat", return_value=dir_st), \
             patch("os.scandir", fake_scandir), \
             patch("os.path.isfile", side_effect=lambda p: p == "/mnt/backup/nightly/small.tar"):
            res = hh.check_files({"watch": [{"path": "/mnt/backup/nightly", "max_age_hours": 26, "min_bytes": 100}]})
        self.assertEqual(res[0]["status"], hh.FAIL)
        self.assertIn("min_bytes", res[0]["detail"])

    def test_validation_rejects_bad_entry(self):
        path = write_json({"files": {"watch": [{"path": "/x", "max_age_hours": "old"}]}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_validation_rejects_unknown_key(self):
        path = write_json({"files": {"watch": [{"path": "/x", "deep": 2}]}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)


class TestCertsCheck(unittest.TestCase):
    def _cert(self, days):
        expiry = datetime.datetime.utcnow() + datetime.timedelta(days=days)
        return {"notAfter": expiry.strftime("%b %d %H:%M:%S %Y UTC")}

    @patch("homelab_health._cert_info")
    def test_fresh_cert_passes(self, mock_ci):
        mock_ci.return_value = self._cert(60)
        res = hh.check_certs({"hosts": ["example.com"], "warn_days": 21, "fail_days": 7})
        self.assertEqual(res[0]["status"], hh.PASS)

    @patch("homelab_health._cert_info")
    def test_soon_cert_warns(self, mock_ci):
        mock_ci.return_value = self._cert(14)
        res = hh.check_certs({"hosts": ["example.com"], "warn_days": 21, "fail_days": 7})
        self.assertEqual(res[0]["status"], hh.WARN)

    @patch("homelab_health._cert_info")
    def test_expiring_cert_fails(self, mock_ci):
        mock_ci.return_value = self._cert(3)
        res = hh.check_certs({"hosts": ["example.com"], "warn_days": 21, "fail_days": 7})
        self.assertEqual(res[0]["status"], hh.FAIL)

    @patch("homelab_health._cert_info", side_effect=Exception("self signed certificate"))
    def test_verification_failure_is_fail(self, _):
        res = hh.check_certs({"hosts": ["nas.lan:8443"], "warn_days": 21, "fail_days": 7})
        self.assertEqual(res[0]["status"], hh.FAIL)
        self.assertIn("self signed", res[0]["detail"])

    def test_validation_rejects_bad_host(self):
        path = write_json({"certs": {"hosts": [42]}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_validation_rejects_warn_below_fail(self):
        path = write_json({"certs": {"hosts": ["x"], "warn_days": 5, "fail_days": 9}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)


class TestSmartCheck(unittest.TestCase):
    @patch("shutil.which", return_value=None)
    def test_smartctl_missing_warns(self, _):
        res = hh.check_smart({"devices": ["/dev/sda"]})
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertIn("not installed", res[0]["detail"])

    @patch("shutil.which", return_value="/usr/bin/smartctl")
    @patch("subprocess.run")
    def test_healthy_disk_passes(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0,
                                          stdout=json.dumps({"smart_status": {"passed": True}}), stderr="")
        res = hh.check_smart({"devices": ["/dev/sda"]})
        self.assertEqual(res[0]["status"], hh.PASS)

    @patch("shutil.which", return_value="/usr/bin/smartctl")
    @patch("subprocess.run")
    def test_failing_disk_fails(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0,
                                          stdout=json.dumps({"smart_status": {"passed": False}}), stderr="")
        res = hh.check_smart({"devices": ["/dev/sda"]})
        self.assertEqual(res[0]["status"], hh.FAIL)

    @patch("shutil.which", return_value="/usr/bin/smartctl")
    @patch("subprocess.run")
    def test_no_health_reported_warns(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=0, stdout=json.dumps({}), stderr="")
        res = hh.check_smart({"devices": ["/dev/nvme0"]})
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertIn("health not reported", res[0]["detail"])

    @patch("shutil.which", return_value="/usr/bin/smartctl")
    @patch("subprocess.run")
    def test_smart_json_permission_denied_message(self, mock_run, _):
        # The exact JSON smartctl -j prints as a normal user on a real machine.
        payload = json.dumps({"smartctl": {
            "messages": [{"string": "Smartctl open device: /dev/nvme0 failed: Permission denied",
                          "severity": "error"}],
            "exit_status": 2}})
        mock_run.return_value = MagicMock(returncode=0, stdout=payload, stderr="")
        res = hh.check_smart({"devices": ["/dev/nvme0"]})
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertIn("needs root", res[0]["detail"])
        self.assertIn("Permission denied", res[0]["detail"])

    @patch("shutil.which", return_value="/usr/bin/smartctl")
    @patch("subprocess.run")
    def test_smart_json_no_such_device_fails(self, mock_run, _):
        payload = json.dumps({"smartctl": {
            "messages": [{"string": "Smartctl open device: /dev/sda failed: No such file or directory",
                          "severity": "error"}],
            "exit_status": 2}})
        mock_run.return_value = MagicMock(returncode=0, stdout=payload, stderr="")
        res = hh.check_smart({"devices": ["/dev/sda"]})
        self.assertEqual(res[0]["status"], hh.FAIL)
        self.assertIn("no such device", res[0]["detail"])

    @patch("shutil.which", return_value="/usr/bin/smartctl")
    @patch("subprocess.run")
    def test_smart_json_other_message_warns_with_it(self, mock_run, _):
        payload = json.dumps({"smartctl": {
            "messages": [{"string": "Something else went wrong", "severity": "error"}],
            "exit_status": 2}})
        mock_run.return_value = MagicMock(returncode=0, stdout=payload, stderr="")
        res = hh.check_smart({"devices": ["/dev/sda"]})
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertEqual(res[0]["detail"], "Something else went wrong")

    @patch("shutil.which", return_value="/usr/bin/smartctl")
    @patch("subprocess.run")
    def test_permission_denied_warns(self, mock_run, _):
        mock_run.return_value = MagicMock(returncode=2, stdout="", stderr="Permission denied")
        res = hh.check_smart({"devices": ["/dev/sda"]})
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertIn("needs root", res[0]["detail"])

    def test_validation_rejects_bad_device(self):
        path = write_json({"smart": {"devices": [None]}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)


class TestRebootCheck(unittest.TestCase):
    def test_off_by_default(self):
        res = hh.check_reboot({})
        self.assertEqual(res, [])
        # reboot is off unless a config says enabled: true
        self.assertNotIn("reboot", hh.load_config(None))

    def test_reboot_required_warns_with_pkgs(self):
        err, out = io.StringIO(), io.StringIO()
        with patch("os.path.exists", return_value=True), \
             patch("builtins.open", MagicMock(return_value=MagicMock(
                 read=lambda: "libc6\n", __enter__=lambda self: self, __exit__=lambda *a: False))), \
             patch("sys.stdout", out), patch("sys.stderr", err):
            res = hh.check_reboot({"enabled": True})
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertIn("libc6", res[0]["detail"])

    @patch("shutil.which", return_value="/usr/bin/needs-restarting")
    @patch("subprocess.run")
    def test_needs_restarting_warns(self, mock_run, _):
        with patch("os.path.exists", return_value=False):
            mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="")
            res = hh.check_reboot({"enabled": True})
        self.assertEqual(res[0]["status"], hh.WARN)

    @patch("shutil.which", return_value=None)
    def test_not_detectable_skips(self, _):
        # No reboot-required file, no needs-restarting, nothing in /boot:
        # the check is skipped, not a claimed PASS.
        with patch("os.path.exists", return_value=False), \
             patch("homelab_health.BOOT_DIR", "/nonexistent-boot-dir"):
            res = hh.check_reboot({"enabled": True})
        self.assertEqual(len(res), 1)
        self.assertIn("_skip", res[0])
        self.assertEqual(res[0]["_skip"], "reboot")
        self.assertEqual(res[0]["_reason"], "cannot tell on this system")

    def test_validation_rejects_non_bool(self):
        path = write_json({"reboot": {"enabled": "yes"}})
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()