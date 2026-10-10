from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailato import api, send_attachment  # noqa: E402
from mailato.api import Attachment, Message, SMTPSettings, Settings  # noqa: E402

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
PDF = b"%PDF-1.4\n% test\n"


def resend_settings(**overrides):
    values = {"mail_from": "Sender <sender@example.com>", "resend_api_key": "re_test"}
    values.update(overrides)
    return Settings(**values)


def smtp_settings(**overrides):
    values = {
        "mail_from": "Sender <sender@example.com>",
        "provider": "smtp",
        "smtp": SMTPSettings(host="smtp.example.com", user="sender@example.com", password="secret"),
    }
    values.update(overrides)
    return Settings(**values)


def full_message(**overrides):
    values = {
        "to": ["recipient@example.com"],
        "subject": "Récapitulatif",
        "text": "Bonjour,\nvoici le récapitulatif.",
        "html": '<p>Bonjour</p><img src="cid:logo">',
        "reply_to": ["reply@example.com"],
        "attachments": [
            Attachment("recap.pdf", PDF, "application/pdf"),
            Attachment("logo.png", PNG, "image/png", content_id="logo"),
        ],
    }
    values.update(overrides)
    return Message(**values)


class ResendPayloadTests(unittest.TestCase):
    def test_payload_carries_text_html_and_inline_image(self):
        payload = api.build_resend_payload(full_message(), resend_settings())

        self.assertEqual(payload["from"], "Sender <sender@example.com>")
        self.assertEqual(payload["to"], ["recipient@example.com"])
        self.assertEqual(payload["reply_to"], ["reply@example.com"])
        self.assertIn("récapitulatif", payload["text"])
        self.assertIn("cid:logo", payload["html"])
        self.assertNotIn("cc", payload)
        pdf, logo = payload["attachments"]
        self.assertEqual(base64.b64decode(pdf["content"]), PDF)
        self.assertEqual(pdf["content_type"], "application/pdf")
        self.assertNotIn("content_id", pdf)
        self.assertEqual(logo["content_id"], "logo")

    def test_text_only_message_has_no_html_or_attachments_key(self):
        payload = api.build_resend_payload(
            full_message(html=None, attachments=[]), resend_settings()
        )
        self.assertNotIn("html", payload)
        self.assertNotIn("attachments", payload)


class MimeTests(unittest.TestCase):
    def test_mime_layout_is_mixed_alternative_related(self):
        mime = api.build_mime_message(full_message(), smtp_settings())

        self.assertEqual(mime.get_content_type(), "multipart/mixed")
        alternative, pdf = mime.get_payload()
        self.assertEqual(alternative.get_content_type(), "multipart/alternative")
        text, related = alternative.get_payload()
        self.assertEqual(text.get_content_type(), "text/plain")
        self.assertIn("récapitulatif", text.get_content())
        self.assertEqual(related.get_content_type(), "multipart/related")
        html, logo = related.get_payload()
        self.assertEqual(html.get_content_type(), "text/html")
        self.assertEqual(logo["Content-ID"], "<logo>")
        self.assertEqual(logo.get_content_disposition(), "inline")
        self.assertEqual(logo.get_content(), PNG)
        self.assertEqual(pdf.get_filename(), "recap.pdf")
        self.assertEqual(pdf.get_content_disposition(), "attachment")
        self.assertEqual(pdf.get_content(), PDF)
        self.assertEqual(mime["Reply-To"], "reply@example.com")
        self.assertNotIn("Bcc", mime)

    def test_text_only_message_is_not_multipart(self):
        mime = api.build_mime_message(
            full_message(html=None, attachments=[]), smtp_settings()
        )
        self.assertEqual(mime.get_content_type(), "text/plain")


class ValidationTests(unittest.TestCase):
    def assert_rejected(self, message, settings, fragment):
        with patch.object(api, "post_email") as post_email, patch.object(
            api, "deliver_smtp_message"
        ) as deliver:
            with self.assertRaises(api.ConfigError) as caught:
                api.send(message, settings)
        self.assertIn(fragment, str(caught.exception))
        post_email.assert_not_called()
        deliver.assert_not_called()

    def test_rejects_invalid_input_before_sending(self):
        cases = [
            (full_message(to=[]), resend_settings(), "At least one to"),
            (full_message(to="recipient@example.com"), resend_settings(), "list of addresses"),
            (full_message(to=["not-an-address"]), resend_settings(), "Invalid to"),
            (full_message(subject="a\nBcc: x@example.com"), resend_settings(), "single line"),
            (full_message(text="  "), resend_settings(), "plain-text body"),
            (full_message(), resend_settings(resend_api_key=None), "RESEND_API_KEY"),
            (full_message(), resend_settings(mail_from=""), "MAIL_FROM"),
            (full_message(), resend_settings(provider="carrier-pigeon"), "Unsupported provider"),
            (full_message(), smtp_settings(smtp=None), "SMTP_HOST"),
            (full_message(html=None), resend_settings(), "need an HTML body"),
            (
                full_message(attachments=[Attachment("../x.pdf", PDF, "application/pdf")]),
                resend_settings(),
                "Invalid attachment filename",
            ),
            (
                full_message(attachments=[Attachment("x.pdf", b"", "application/pdf")]),
                resend_settings(),
                "empty",
            ),
            (
                full_message(attachments=[Attachment("x.pdf", PDF, "application/pdf")]),
                resend_settings(max_attachment_bytes=4),
                "per-file limit",
            ),
            (full_message(), resend_settings(allowed_domains=["school.fr"]), "not allowed"),
            (
                full_message(cc=["other@example.com"]),
                resend_settings(max_recipients=1),
                "max_recipients",
            ),
        ]
        for message, settings, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assert_rejected(message, settings, fragment)

    def test_allowed_domain_passes(self):
        with patch.object(api, "post_email", return_value={"id": "email_1"}):
            result = api.send(full_message(), resend_settings(allowed_domains=["Example.com"]))
        self.assertEqual(result.message_id, "email_1")

    def test_secrets_are_not_in_repr(self):
        text = repr(smtp_settings()) + repr(resend_settings())
        self.assertNotIn("secret", text)
        self.assertNotIn("re_test", text)


class SendTests(unittest.TestCase):
    def test_resend_send_forwards_idempotency_key(self):
        with patch.object(api, "post_email", return_value={"id": "email_1"}) as post_email:
            result = api.send(full_message(), resend_settings(), idempotency_key="recap-1")

        self.assertEqual(
            (result.provider, result.message_id, result.attempts, result.idempotency_key),
            ("resend", "email_1", 1, "recap-1"),
        )
        endpoint, api_key, payload = post_email.call_args.args
        self.assertEqual(endpoint, send_attachment.DEFAULT_RESEND_ENDPOINT)
        self.assertEqual(api_key, "re_test")
        self.assertEqual(payload["subject"], "Récapitulatif")
        self.assertEqual(post_email.call_args.kwargs["idempotency_key"], "recap-1")

    def test_retries_keep_the_same_idempotency_key(self):
        delays = []
        outcomes = [
            api.NetworkSendError("down"),
            api.ResendAPIError(429, "rate_limit_exceeded", "slow down"),
            {"id": "email_3"},
        ]
        with patch.object(api, "post_email", side_effect=outcomes) as post_email:
            result = api.send(full_message(), resend_settings(retries=2), sleep=delays.append)

        self.assertEqual(result.attempts, 3)
        self.assertEqual(delays, [1, 2])
        keys = {call.kwargs["idempotency_key"] for call in post_email.call_args_list}
        self.assertEqual(len(keys), 1)
        self.assertTrue(keys.pop().startswith("mailato-"))

    def test_permanent_error_is_not_retried(self):
        error = api.ResendAPIError(403, "validation_error", "domain not verified")
        with patch.object(api, "post_email", side_effect=error) as post_email:
            with self.assertRaises(api.ResendAPIError) as caught:
                api.send(full_message(), resend_settings(retries=3), sleep=self.fail)
        self.assertEqual(post_email.call_count, 1)
        self.assertEqual(caught.exception.attempts, 1)

    def test_retryable_error_gives_up_after_retries(self):
        with patch.object(api, "post_email", side_effect=api.NetworkSendError("down")) as post_email:
            with self.assertRaises(api.NetworkSendError) as caught:
                api.send(full_message(), resend_settings(retries=1), sleep=lambda _: None)
        self.assertEqual(post_email.call_count, 2)
        self.assertEqual(caught.exception.attempts, 2)

    def test_smtp_send_delivers_to_every_recipient_including_bcc(self):
        sent = {}

        class FakeSMTP:
            def __init__(self, host, port, timeout=None, context=None):
                sent["server"] = (host, port)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def login(self, user, password):
                sent["login"] = (user, password)

            def send_message(self, message, from_addr=None, to_addrs=None):
                sent["from"] = from_addr
                sent["to"] = to_addrs
                sent["message"] = message
                return {}

        message = full_message(cc=["copy@example.com"], bcc=["hidden@example.com"])
        with patch.object(send_attachment.smtplib, "SMTP_SSL", FakeSMTP):
            result = api.send(message, smtp_settings())

        self.assertEqual(sent["server"], ("smtp.example.com", 465))
        self.assertEqual(sent["login"], ("sender@example.com", "secret"))
        self.assertEqual(sent["from"], "sender@example.com")
        self.assertEqual(
            sent["to"], ["recipient@example.com", "copy@example.com", "hidden@example.com"]
        )
        self.assertNotIn("hidden@example.com", sent["message"].as_string())
        self.assertEqual(result.provider, "smtp")
        self.assertEqual(result.message_id, sent["message"]["Message-ID"])

    def test_log_matches_cli_format_and_hides_body_and_bcc(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "nested" / "send-log.jsonl"
            settings = resend_settings(log_file=log_file)
            message = full_message(bcc=["hidden@example.com"])
            with patch.object(api, "post_email", return_value={"id": "email_1"}):
                api.send(message, settings, audit_id="audit-1")
            with patch.object(
                api, "post_email", side_effect=api.ResendAPIError(403, "validation_error", "no")
            ):
                with self.assertRaises(api.SendError):
                    api.send(message, settings, audit_id="audit-2")

            raw = log_file.read_text(encoding="utf-8")
            ok, failed = [json.loads(line) for line in raw.splitlines()]

        self.assertEqual((ok["status"], ok["email_id"], ok["audit_id"]), ("success", "email_1", "audit-1"))
        self.assertEqual(ok["bcc_count"], 1)
        self.assertEqual(ok["attachments"][0]["filename"], "recap.pdf")
        self.assertEqual(ok["attachments"][0]["size_bytes"], len(PDF))
        self.assertEqual((failed["status"], failed["email_id"]), ("failed", None))
        self.assertIn("validation_error", failed["error"])
        for forbidden in ("hidden@example.com", "Bonjour", "re_test"):
            self.assertNotIn(forbidden, raw)
        self.assertEqual(
            set(ok),
            {
                "timestamp", "status", "from", "to", "cc", "bcc_count", "reply_to",
                "subject", "attachments", "attempts", "email_id", "audit_id", "error",
            },
        )


class SettingsFromEnvTests(unittest.TestCase):
    def test_resend_environment(self):
        settings = Settings.from_env(
            {"RESEND_API_KEY": "re_test", "MAIL_FROM": "Sender <sender@example.com>"}
        )
        self.assertEqual(settings.provider, "resend")
        self.assertEqual(settings.resend_api_key, "re_test")
        self.assertIsNone(settings.smtp)

    def test_smtp_environment_and_overrides(self):
        settings = Settings.from_env(
            {
                "MAILATO_PROVIDER": "SMTP",
                "MAIL_FROM": "Sender <sender@example.com>",
                "SMTP_HOST": "ssl0.ovh.net",
                "SMTP_PORT": "587",
                "SMTP_SECURITY": "starttls",
                "SMTP_USER": "sender@example.com",
                "SMTP_PASSWORD": "secret",
            },
            retries=0,
        )
        self.assertEqual(settings.provider, "smtp")
        self.assertEqual((settings.smtp.host, settings.smtp.port), ("ssl0.ovh.net", 587))
        self.assertEqual(settings.smtp.security, "starttls")
        self.assertEqual(settings.retries, 0)

    def test_bad_port_is_a_config_error(self):
        with self.assertRaises(api.ConfigError):
            Settings.from_env({"MAILATO_PROVIDER": "smtp", "SMTP_PORT": "abc"})


if __name__ == "__main__":
    unittest.main()
