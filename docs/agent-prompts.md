# Agent Prompt Templates

Use these prompts when another coding agent needs to send generated files with
Mailato.

## Preview First

```text
Complete the task, then prepare an email preview for the final generated files.

Rules:
- Do not ask for or print RESEND_API_KEY or SMTP_PASSWORD.
- Verify every attachment exists before invoking Mailato.
- Use source ~/.zshrc before the command if the environment is not already loaded.
- Use --dry-run-json and report the parsed JSON preview.
- Do not send until I explicitly confirm.

Command shape:

source ~/.zshrc
mailato send \
  --to recipient@example.com \
  --subject "Email subject" \
  --body-file "/absolute/path/to/body.txt" \
  --file "/absolute/path/to/file-1" \
  --file "/absolute/path/to/file-2" \
  --dry-run-json
```

## Send After Confirmation

```text
Send the already-previewed files.

Rules:
- Do not ask for or print RESEND_API_KEY or SMTP_PASSWORD.
- Use Mailato, not raw SMTP scripts.
- Use --json --yes so the result is machine-readable.
- If sending succeeds, report the provider message id.
- If sending fails, report the non-sensitive command and error.

source ~/.zshrc
mailato send \
  --to recipient@example.com \
  --subject "Email subject" \
  --body-file "/absolute/path/to/body.txt" \
  --file "/absolute/path/to/file-1" \
  --file "/absolute/path/to/file-2" \
  --json \
  --yes
```

## Manifest Workflow

```text
Create a Mailato manifest next to the generated files, preview it, then wait
for confirmation.

Use:
mailato manifest create ...
mailato send --manifest send.json --dry-run-json

After confirmation:
mailato send --manifest send.json --json --yes
```

## Safety Policy Workflow

```text
Use local send policies:
- allow recipient domain: example.com
- allow extensions: pdf, docx
- max recipients: 3

mailato send \
  --manifest send.json \
  --allow-domain example.com \
  --allow-extension pdf \
  --allow-extension docx \
  --max-recipients 3 \
  --dry-run-json
```
