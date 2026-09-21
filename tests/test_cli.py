import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailato import cli  # noqa: E402


class CliTests(unittest.TestCase):
    def test_doctor_json_reports_environment(self):
        stdout = io.StringIO()
        with patch.dict(
            os.environ,
            {
                "RESEND_API_KEY": "re_test",
                "MAIL_FROM": "Sender <sender@example.com>",
            },
            clear=True,
        ), contextlib.redirect_stdout(stdout):
            status = cli.main(["doctor", "--json", "--no-config"])

        self.assertEqual(status, 0)
        data = json.loads(stdout.getvalue())
        self.assertEqual(data["status"], "ok")

    def test_doctor_json_reports_smtp_environment(self):
        stdout = io.StringIO()
        with patch.dict(
            os.environ,
            {
                "MAILATO_PROVIDER": "smtp",
                "MAIL_FROM": "Sender <sender@example.com>",
                "SMTP_HOST": "ssl0.ovh.net",
                "SMTP_PORT": "465",
                "SMTP_USER": "sender@example.com",
                "SMTP_PASSWORD": "secret",
                "SMTP_SECURITY": "ssl",
            },
            clear=True,
        ), contextlib.redirect_stdout(stdout):
            status = cli.main(["doctor", "--json", "--no-config"])

        self.assertEqual(status, 0)
        data = json.loads(stdout.getvalue())
        self.assertEqual(data["status"], "ok")

    def test_manifest_create_writes_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "send.json"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                status = cli.main(
                    [
                        "manifest",
                        "create",
                        "--to",
                        "recipient@example.com",
                        "--subject",
                        "Subject",
                        "--body-file",
                        "body.txt",
                        "--file",
                        "out/a.pdf",
                        "--file",
                        "out/b.pdf",
                        "--output",
                        str(output),
                    ]
                )

            data = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(status, 0)
        self.assertEqual(data["to"], ["recipient@example.com"])
        self.assertEqual(data["files"], ["out/a.pdf", "out/b.pdf"])

    def test_manifest_create_allows_no_files(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            status = cli.main(
                [
                    "manifest",
                    "create",
                    "--to",
                    "recipient@example.com",
                    "--subject",
                    "Subject",
                    "--body-file",
                    "body.txt",
                ]
            )

        data = json.loads(stdout.getvalue())
        self.assertEqual(status, 0)
        self.assertEqual(data["to"], ["recipient@example.com"])
        self.assertNotIn("files", data)

    def test_test_subcommand_dry_run_json(self):
        stdout = io.StringIO()
        with patch.dict(
            os.environ,
            {"MAIL_FROM": "Sender <sender@example.com>"},
            clear=True,
        ), contextlib.redirect_stdout(stdout):
            status = cli.main(["test", "--to", "recipient@example.com", "--dry-run-json"])

        self.assertEqual(status, 0)
        data = json.loads(stdout.getvalue())
        self.assertEqual(data["status"], "preview")
        self.assertEqual(data["to"], ["recipient@example.com"])


if __name__ == "__main__":
    unittest.main()
