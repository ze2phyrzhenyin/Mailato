import base64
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

from mailato import send_attachment  # noqa: E402


class SendAttachmentTests(unittest.TestCase):
    def test_parse_recipients_accepts_repeated_and_comma_separated_values(self):
        self.assertEqual(
            send_attachment.parse_recipients(
                ["first@example.com, second@example.com", "third@example.com"]
            ),
            ["first@example.com", "second@example.com", "third@example.com"],
        )

    def test_parse_recipients_rejects_empty_values(self):
        with self.assertRaises(send_attachment.ConfigError):
            send_attachment.parse_recipients([" , "])

    def test_validate_attachment_rejects_missing_file(self):
        with self.assertRaises(send_attachment.ConfigError):
            send_attachment.validate_attachment(Path("/tmp/does-not-exist"), 1024)

    def test_validate_attachment_rejects_configured_size_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attachment.txt"
            path.write_bytes(b"hello")

            with self.assertRaises(send_attachment.ConfigError):
                send_attachment.validate_attachment(path, 4)

    def test_validate_attachments_rejects_combined_encoded_size_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first.txt"
            second = Path(tmp) / "second.txt"
            first.write_bytes(b"hello")
            second.write_bytes(b"world")

            with patch.object(send_attachment, "RESEND_ENCODED_LIMIT_BYTES", 12):
                with self.assertRaises(send_attachment.ConfigError):
                    send_attachment.validate_attachments([first, second], 1024)

    def test_build_payload_uses_base64_content_for_multiple_attachments(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first.txt"
            second = Path(tmp) / "second.txt"
            first.write_bytes(b"hello")
            second.write_bytes(b"world")

            payload = send_attachment.build_payload(
                mail_from="Sender <sender@example.com>",
                to=["recipient@example.com"],
                cc=["copy@example.com"],
                bcc=["hidden@example.com"],
                reply_to=["reply@example.com"],
                subject="Subject",
                body="Body",
                attachment_paths=[first, second],
            )

        self.assertEqual(payload["from"], "Sender <sender@example.com>")
        self.assertEqual(payload["to"], ["recipient@example.com"])
        self.assertEqual(payload["cc"], ["copy@example.com"])
        self.assertEqual(payload["bcc"], ["hidden@example.com"])
        self.assertEqual(payload["reply_to"], ["reply@example.com"])
        self.assertEqual(payload["subject"], "Subject")
        self.assertEqual(payload["text"], "Body")
        self.assertEqual(payload["attachments"][0]["filename"], "first.txt")
        self.assertEqual(
            payload["attachments"][0]["content"],
            base64.b64encode(b"hello").decode("ascii"),
        )
        self.assertEqual(payload["attachments"][1]["filename"], "second.txt")
        self.assertEqual(
            payload["attachments"][1]["content"],
            base64.b64encode(b"world").decode("ascii"),
        )

    def test_prepare_email_reads_manifest_relative_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body = root / "body.txt"
            first = root / "first.txt"
            second = root / "nested" / "second.txt"
            manifest = root / "send.json"
            second.parent.mkdir()
            body.write_text("Body from file", encoding="utf-8")
            first.write_bytes(b"hello")
            second.write_bytes(b"world")
            manifest.write_text(
                json.dumps(
                    {
                        "to": "recipient@example.com",
                        "cc": ["copy@example.com"],
                        "bcc": "hidden@example.com",
                        "reply_to": "reply@example.com",
                        "subject": "Manifest subject",
                        "body_file": "body.txt",
                        "files": ["first.txt", "nested/second.txt"],
                        "max_mb": 1,
                        "retries": 0,
                        "log_file": "send-log.jsonl",
                    }
                ),
                encoding="utf-8",
            )

            args = send_attachment.parse_args(["--manifest", str(manifest)])
            with patch.dict(
                os.environ,
                {"MAIL_FROM": "Sender <sender@example.com>"},
                clear=True,
            ):
                email = send_attachment.prepare_email(args)

        self.assertEqual(email.to, ["recipient@example.com"])
        self.assertEqual(email.cc, ["copy@example.com"])
        self.assertEqual(email.bcc, ["hidden@example.com"])
        self.assertEqual(email.reply_to, ["reply@example.com"])
        self.assertEqual(email.subject, "Manifest subject")
        self.assertEqual(email.body, "Body from file")
        self.assertEqual([path.name for path in email.attachment_paths], ["first.txt", "second.txt"])
        self.assertEqual(email.retries, 0)
        self.assertEqual(email.log_file.resolve(), (manifest.parent / "send-log.jsonl").resolve())

    def test_prepare_email_allows_plain_text_without_attachments(self):
        args = send_attachment.parse_args(
            [
                "--to",
                "recipient@example.com",
                "--subject",
                "Subject",
                "--body",
                "Body",
            ]
        )
        with patch.dict(
            os.environ,
            {"MAIL_FROM": "Sender <sender@example.com>"},
            clear=True,
        ):
            email = send_attachment.prepare_email(args)

        self.assertEqual(email.to, ["recipient@example.com"])
        self.assertEqual(email.subject, "Subject")
        self.assertEqual(email.body, "Body")
        self.assertEqual(email.attachment_paths, [])
        self.assertEqual(email.attachments, [])

    def test_prepare_email_reads_default_reply_to_from_environment(self):
        args = send_attachment.parse_args(
            [
                "--to",
                "recipient@example.com",
                "--subject",
                "Subject",
                "--body",
                "Body",
            ]
        )
        with patch.dict(
            os.environ,
            {
                "MAIL_FROM": "Rex <noreply@rex31.com>",
                "MAIL_REPLY_TO": "rex31fr@hotmail.com",
            },
            clear=True,
        ):
            email = send_attachment.prepare_email(args)

        self.assertEqual(email.mail_from, "Rex <noreply@rex31.com>")
        self.assertEqual(email.reply_to, ["rex31fr@hotmail.com"])

    def test_prepare_email_expands_globs_and_computes_checksums(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "first.txt"
            second = root / "second.txt"
            first.write_bytes(b"hello")
            second.write_bytes(b"world")

            args = send_attachment.parse_args(
                [
                    "--to",
                    "recipient@example.com",
                    "--subject",
                    "Subject",
                    "--body",
                    "Body",
                    "--file",
                    str(root / "*.txt"),
                    "--checksum",
                    "--allow-extension",
                    ".txt",
                    "--allow-domain",
                    "example.com",
                ]
            )
            with patch.dict(
                os.environ,
                {"MAIL_FROM": "Sender <sender@example.com>"},
                clear=True,
            ):
                email = send_attachment.prepare_email(args)

        self.assertEqual([path.name for path in email.attachment_paths], ["first.txt", "second.txt"])
        self.assertEqual(len(email.checksums), 2)

    def test_prepare_email_reads_smtp_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attachment.txt"
            path.write_bytes(b"hello")
            args = send_attachment.parse_args(
                [
                    "--provider",
                    "smtp",
                    "--to",
                    "recipient@example.com",
                    "--subject",
                    "Subject",
                    "--body",
                    "Body",
                    "--file",
                    str(path),
                ]
            )

            with patch.dict(
                os.environ,
                {
                    "MAIL_FROM": "Sender <sender@example.com>",
                    "SMTP_HOST": "ssl0.ovh.net",
                    "SMTP_PORT": "465",
                    "SMTP_USER": "sender@example.com",
                    "SMTP_PASSWORD": "secret",
                    "SMTP_SECURITY": "ssl",
                },
                clear=True,
            ):
                email = send_attachment.prepare_email(args)

        self.assertEqual(email.provider, "smtp")
        self.assertEqual(email.smtp_host, "ssl0.ovh.net")
        self.assertEqual(email.smtp_port, 465)
        self.assertEqual(email.smtp_user, "sender@example.com")
        self.assertEqual(email.smtp_password, "secret")
        self.assertEqual(email.smtp_security, "ssl")
        self.assertTrue(send_attachment.preview_dict(email)["smtp"]["user_configured"])

    def test_prepare_email_rejects_disallowed_recipient_domain(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attachment.txt"
            path.write_bytes(b"hello")
            args = send_attachment.parse_args(
                [
                    "--to",
                    "recipient@blocked.example",
                    "--subject",
                    "Subject",
                    "--body",
                    "Body",
                    "--file",
                    str(path),
                    "--allow-domain",
                    "example.com",
                ]
            )

            with patch.dict(
                os.environ,
                {"MAIL_FROM": "Sender <sender@example.com>"},
                clear=True,
            ), self.assertRaises(send_attachment.ConfigError):
                send_attachment.prepare_email(args)

    def test_prepare_email_can_zip_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "out"
            source.mkdir()
            (source / "result.txt").write_text("hello", encoding="utf-8")
            args = send_attachment.parse_args(
                [
                    "--to",
                    "recipient@example.com",
                    "--subject",
                    "Subject",
                    "--body",
                    "Body",
                    "--zip",
                    str(source),
                    "--zip-name",
                    "results.zip",
                ]
            )
            with patch.dict(
                os.environ,
                {"MAIL_FROM": "Sender <sender@example.com>"},
                clear=True,
            ):
                email = send_attachment.prepare_email(args)

            try:
                self.assertEqual(email.attachment_paths[0].name, "results.zip")
                self.assertTrue(email.attachment_paths[0].is_file())
            finally:
                send_attachment.cleanup_prepared_email(email)

    def test_main_without_yes_prints_preview_and_does_not_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first.txt"
            second = Path(tmp) / "second.txt"
            first.write_bytes(b"hello")
            second.write_bytes(b"world")

            with patch.dict(
                os.environ,
                {
                    "RESEND_API_KEY": "re_test",
                    "MAIL_FROM": "Sender <sender@example.com>",
                },
                clear=True,
            ), patch.object(send_attachment, "post_email") as post_email:
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    status = send_attachment.main(
                        [
                            "--to",
                            "recipient@example.com",
                            "--subject",
                            "Subject",
                            "--body",
                            "Body",
                            "--file",
                            str(first),
                            "--file",
                            str(second),
                        ]
                    )

        self.assertEqual(status, 2)
        post_email.assert_not_called()

    def test_main_dry_run_json_returns_success_without_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attachment.txt"
            path.write_bytes(b"hello")

            with patch.dict(
                os.environ,
                {"MAIL_FROM": "Sender <sender@example.com>"},
                clear=True,
            ):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    status = send_attachment.main(
                        [
                            "--to",
                            "recipient@example.com",
                            "--subject",
                            "Subject",
                            "--body",
                            "Body",
                            "--file",
                            str(path),
                            "--dry-run-json",
                        ]
                    )

        self.assertEqual(status, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["status"], "preview")
        self.assertEqual(payload["bcc_count"], 0)

    def test_append_send_log_omits_body_and_bcc_addresses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attachment.txt"
            path.write_bytes(b"hello")
            log_file = Path(tmp) / "send-log.jsonl"
            email = send_attachment.PreparedEmail(
                provider="resend",
                mail_from="Sender <sender@example.com>",
                to=["recipient@example.com"],
                cc=["copy@example.com"],
                bcc=["hidden@example.com"],
                reply_to=[],
                subject="Subject",
                body="Secret body",
                attachment_paths=[path],
                attachments=[(path, 5)],
                max_bytes=1024,
                endpoint="https://api.resend.com/emails",
                retries=0,
                log_file=log_file,
                idempotency_key="key",
                audit_id="audit-1",
                checksum=True,
                append_attachment_list=True,
                checksums={str(path): "abc123"},
                cleanup_dirs=[],
            )

            send_attachment.append_send_log(
                log_file,
                status="success",
                email=email,
                attempts=1,
                email_id="email_123",
            )

            record = json.loads(log_file.read_text(encoding="utf-8"))

        self.assertNotIn("body", record)
        self.assertNotIn("hidden@example.com", json.dumps(record))
        self.assertEqual(record["bcc_count"], 1)
        self.assertEqual(
            record["attachments"],
            [{"filename": "attachment.txt", "size_bytes": 5, "sha256": "abc123"}],
        )
        self.assertEqual(record["audit_id"], "audit-1")

    def test_build_smtp_message_omits_bcc_and_attaches_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attachment.txt"
            path.write_text("hello", encoding="utf-8")
            email = send_attachment.PreparedEmail(
                provider="smtp",
                mail_from="Sender <sender@example.com>",
                to=["recipient@example.com"],
                cc=["copy@example.com"],
                bcc=["hidden@example.com"],
                reply_to=["reply@example.com"],
                subject="Subject",
                body="Body",
                attachment_paths=[path],
                attachments=[(path, 5)],
                max_bytes=1024,
                endpoint="https://api.resend.com/emails",
                retries=0,
                log_file=None,
                idempotency_key="key",
                audit_id=None,
                checksum=False,
                append_attachment_list=False,
                checksums={},
                cleanup_dirs=[],
                smtp_host="ssl0.ovh.net",
                smtp_port=465,
                smtp_user="sender@example.com",
                smtp_password="secret",
                smtp_security="ssl",
            )

            message = send_attachment.build_smtp_message(email)

        self.assertEqual(message["From"], "Sender <sender@example.com>")
        self.assertEqual(message["To"], "recipient@example.com")
        self.assertEqual(message["Cc"], "copy@example.com")
        self.assertEqual(message["Reply-To"], "reply@example.com")
        self.assertNotIn("Bcc", message)
        self.assertEqual([part.get_filename() for part in message.iter_attachments()], ["attachment.txt"])

    def test_send_smtp_email_uses_ssl_login_and_envelope_recipients(self):
        captured = {}

        class FakeSMTP:
            def __init__(self, host, port, *, timeout, context):
                captured["host"] = host
                captured["port"] = port
                captured["timeout"] = timeout
                captured["context"] = context

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def login(self, user, password):
                captured["login"] = (user, password)

            def send_message(self, message, *, from_addr, to_addrs):
                captured["message"] = message
                captured["from_addr"] = from_addr
                captured["to_addrs"] = to_addrs
                return {}

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attachment.txt"
            path.write_text("hello", encoding="utf-8")
            email = send_attachment.PreparedEmail(
                provider="smtp",
                mail_from="Sender <sender@example.com>",
                to=["recipient@example.com"],
                cc=["copy@example.com"],
                bcc=["hidden@example.com"],
                reply_to=[],
                subject="Subject",
                body="Body",
                attachment_paths=[path],
                attachments=[(path, 5)],
                max_bytes=1024,
                endpoint="https://api.resend.com/emails",
                retries=0,
                log_file=None,
                idempotency_key="key",
                audit_id=None,
                checksum=False,
                append_attachment_list=False,
                checksums={},
                cleanup_dirs=[],
                smtp_host="ssl0.ovh.net",
                smtp_port=465,
                smtp_user="sender@example.com",
                smtp_password="secret",
                smtp_security="ssl",
                smtp_timeout=12,
            )

            with patch.object(send_attachment.smtplib, "SMTP_SSL", FakeSMTP):
                response = send_attachment.send_smtp_email(email)

        self.assertTrue(response["id"])
        self.assertEqual(captured["host"], "ssl0.ovh.net")
        self.assertEqual(captured["port"], 465)
        self.assertEqual(captured["timeout"], 12)
        self.assertIsNotNone(captured["context"])
        self.assertEqual(captured["login"], ("sender@example.com", "secret"))
        self.assertEqual(captured["from_addr"], "sender@example.com")
        self.assertEqual(
            captured["to_addrs"],
            ["recipient@example.com", "copy@example.com", "hidden@example.com"],
        )
        self.assertNotIn("Bcc", captured["message"])

    def test_send_with_retries_retries_transient_error(self):
        calls = {"count": 0}

        def fake_post_email(endpoint, api_key, payload, *, idempotency_key=None, timeout=30):
            calls["count"] += 1
            if calls["count"] == 1:
                raise send_attachment.NetworkSendError("temporary network failure")
            return {"id": "email_123"}

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), patch.object(
            send_attachment,
            "post_email",
            fake_post_email,
        ), patch.object(
            send_attachment.time,
            "sleep",
        ):
            response, attempts = send_attachment.send_with_retries(
                "https://api.resend.com/emails",
                "re_test",
                {"from": "Sender <sender@example.com>"},
                retries=1,
                idempotency_key="key",
            )

        self.assertEqual(response, {"id": "email_123"})
        self.assertEqual(attempts, 2)
        self.assertEqual(calls["count"], 2)

    def test_post_email_sends_expected_headers_and_json(self):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self):
                return b'{"id":"email_123"}'

        def fake_urlopen(request, timeout, context):
            captured["timeout"] = timeout
            captured["context"] = context
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse()

        with patch.object(send_attachment, "urlopen", fake_urlopen):
            response = send_attachment.post_email(
                "https://api.resend.com/emails",
                "re_test",
                {"from": "Sender <sender@example.com>"},
                idempotency_key="mailato-test",
            )

        self.assertEqual(response, {"id": "email_123"})
        self.assertEqual(captured["url"], "https://api.resend.com/emails")
        self.assertEqual(captured["timeout"], 30)
        self.assertIsNotNone(captured["context"])
        self.assertEqual(captured["headers"]["Authorization"], "Bearer re_test")
        self.assertEqual(captured["headers"]["Content-type"], "application/json")
        self.assertEqual(captured["headers"]["Idempotency-key"], "mailato-test")
        self.assertEqual(
            captured["headers"]["User-agent"],
            send_attachment.USER_AGENT,
        )
        self.assertEqual(captured["body"], {"from": "Sender <sender@example.com>"})


if __name__ == "__main__":
    unittest.main()
