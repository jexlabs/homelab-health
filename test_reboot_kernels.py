import os, tempfile, unittest
from unittest.mock import patch
import homelab_health as hh


def make_boot(tmp):
    for v in ("6.8.0-45-generic", "6.8.0-49-generic"):
        with open(os.path.join(tmp, f"vmlinuz-{v}"), "w") as f:
            f.write("not really a kernel")
    return tmp


class TestKernelComparison(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.boot = self.tmp.name

    def check(self, running):
        with patch("homelab_health.BOOT_DIR", self.boot), \
             patch("os.path.exists", return_value=False), \
             patch("shutil.which", return_value=None), \
             patch("platform.release", return_value=running):
            return hh.check_reboot({"enabled": True})

    def test_newer_kernel_warns(self):
        make_boot(self.boot)
        res = self.check("6.8.0-45-generic")
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertIn("6.8.0-49-generic", res[0]["detail"])
        self.assertIn("6.8.0-45-generic", res[0]["detail"])

    def test_running_is_newest_passes(self):
        make_boot(self.boot)
        res = self.check("6.8.0-49-generic")
        self.assertEqual(res[0]["status"], hh.PASS)
        self.assertIn("newest", res[0]["detail"])

    def test_proxmox_natural_sort(self):
        # 10 must beat 4: natural sort, not text sort ("10" < "4" as text).
        with open(os.path.join(self.boot, "vmlinuz-6.8.12-4-pve"), "w") as f:
            f.write("x")
        with open(os.path.join(self.boot, "vmlinuz-6.8.12-10-pve"), "w") as f:
            f.write("x")
        res = self.check("6.8.12-4-pve")
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertIn("6.8.12-10-pve", res[0]["detail"])

    def test_empty_boot_dir_skips(self):
        res = self.check("6.8.0-45-generic")
        self.assertIn("_skip", res[0])
        self.assertEqual(res[0]["_reason"], "cannot tell on this system")

    def test_running_kernel_not_listed_skips(self):
        make_boot(self.boot)
        res = self.check("5.15.0-99-custom")
        self.assertIn("_skip", res[0])

    def test_reboot_required_file_still_wins(self):
        make_boot(self.boot)
        with patch("homelab_health.BOOT_DIR", self.boot), \
             patch("homelab_health.REBOOT_REQUIRED", os.path.join(self.boot, "rr")), \
             patch("shutil.which", return_value=None):
            with open(os.path.join(self.boot, "rr"), "w") as f:
                f.write("")
            res = hh.check_reboot({"enabled": True})
        self.assertEqual(res[0]["status"], hh.WARN)
        self.assertIn("restart required", res[0]["detail"])

    def test_natural_key_orders_pve(self):
        versions = ["6.8.12-4-pve", "6.8.12-10-pve", "6.8.12-2-pve"]
        newest = sorted(versions, key=hh._natural_key, reverse=True)[0]
        self.assertEqual(newest, "6.8.12-10-pve")


if __name__ == "__main__":
    unittest.main()