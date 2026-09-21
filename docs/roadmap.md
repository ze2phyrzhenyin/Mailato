# Roadmap

Mailato's product direction is safe local-to-email delivery for terminal
workflows, coding agents, and automation scripts.

## Current Scope

- Resend provider
- SMTP provider for existing mailbox accounts
- Local attachment delivery
- Manifest automation
- Sanitized logs
- Safety policies
- Agent-friendly JSON output

## Next High-Value Work

1. Add a stable public Python API around the internal send pipeline.
2. Add signed manifest support for stricter agent workflows.
3. Add optional S3/R2 upload plus email link delivery for files that exceed
   email attachment limits.
4. Add a plugin-style provider interface.
5. Add AWS SES provider support.
6. Add Slack, Discord, Telegram, and webhook delivery targets as separate
   delivery modes, not email providers.
7. Add a local web UI for manifest editing, preview, and log review.

## Provider Policy

Resend remains the default and best-supported provider. Other providers should
only be added when they can preserve Mailato's security model:

- no secrets in manifests
- no body or attachment contents in logs
- explicit confirmation for real sends
- structured dry-run output
- clear error messages

## Out Of Scope For Now

- Bulk marketing email
- Mailing list management
- Inbound email processing
- Storing attachment contents in Mailato logs
