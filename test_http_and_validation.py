import os, tempfile, unittest, unittest.mock
import homelab_health as hh

class TestYamlConfig(unittest.TestCase):
    def test_yaml_config(self):
        yaml_text = "memory:\n  warn_pct: 60\n  fail_pct: 85\n"
        with tempfile.NamedTemporaryFile(suffix=".yaml", mode="w", delete=False) as f:
            f.write(yaml_text); f.flush(); path = f.name
        try:
            if hh.HAS_YAML:
                cfg = hh.load_config(path)
                self.assertEqual(cfg["memory"]["warn_pct"], 60)
                self.assertEqual(cfg["memory"]["fail_pct"], 85)
            else:
                with self.assertRaises(RuntimeError) as ctx:
                    hh.load_config(path)
                self.assertIn("PyYAML is required", str(ctx.exception))
        finally:
            os.unlink(path)

class TestHttpOneSidedOverride(unittest.TestCase):
    def test_warn_ms_only_override_rejected(self):
        data = {"http": {"warn_ms": 6000}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            import json; json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

    def test_fail_ms_only_override_rejected(self):
        data = {"http": {"fail_ms": 1000}}
        with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as f:
            import json; json.dump(data, f); f.flush(); path = f.name
        try:
            with self.assertRaises(ValueError):
                hh.load_config(path)
        finally:
            os.unlink(path)

class TestContainersEmptyPs(unittest.TestCase):
    def test_empty_ps_no_names_gives_nothing_to_check(self):
        cfg = hh.load_config(None)
        with unittest.mock.patch("shutil.which", return_value="/usr/bin/docker"), \
             unittest.mock.patch("subprocess.run", return_value=unittest.mock.MagicMock(returncode=0, stdout="", stderr="")):
            results = hh.run_all_checks(cfg, checks=["containers"])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], hh.WARN)
        self.assertIn("nothing to check", results[0]["detail"])
        self.assertEqual(hh.compute_exit_code(results), 1)

if __name__ == "__main__":
    unittest.main()
