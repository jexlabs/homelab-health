import io, json, unittest
from unittest.mock import patch
import homelab_health as hh


class TestJsonSchema(unittest.TestCase):
    @patch("homelab_health.run_all_checks", return_value=[{"check": "disk:/", "status": hh.PASS, "detail": "ok"}])
    def test_json_has_schema_fields(self, _):
        out = io.StringIO()
        with patch("sys.stdout", out):
            hh.main(["--json", "--no-color"])
        report = json.loads(out.getvalue())
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["tool_version"], hh.__version__)
        self.assertIsInstance(report["host"], str)
        self.assertTrue(report["host"])
        self.assertRegex(report["checked_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertIn("results", report)
        self.assertIn("exit_code", report)
        self.assertIn("summary", report)

    @patch("homelab_health.run_all_checks", return_value=[{"check": "x", "status": hh.PASS, "detail": "ok", "host": "server2"}])
    def test_host_field_on_prefixed_result(self, _):
        out = io.StringIO()
        with patch("sys.stdout", out):
            hh.main(["--json", "--no-color"])
        report = json.loads(out.getvalue())
        self.assertEqual(report["results"][0]["host"], "server2")


if __name__ == "__main__":
    unittest.main()