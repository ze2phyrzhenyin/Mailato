# GitHub Actions

Mailato can run in CI when `RESEND_API_KEY` and `MAIL_FROM` are provided as
GitHub secrets.

## Example Workflow

```yaml
name: Deliver artifacts

on:
  workflow_dispatch:

jobs:
  deliver:
    runs-on: ubuntu-latest
    env:
      RESEND_API_KEY: ${{ secrets.RESEND_API_KEY }}
      MAIL_FROM: ${{ secrets.MAIL_FROM }}

    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Install Mailato
        run: python -m pip install git+https://github.com/ze2phyrzhenyin/Mailato.git

      - name: Build files
        run: |
          mkdir -p out
          echo "Hello from CI" > out/result.txt
          echo "Please see attached files." > body.txt

      - name: Preview
        run: |
          mailato send \
            --to recipient@example.com \
            --subject "CI results" \
            --body-file body.txt \
            --file out/result.txt \
            --dry-run-json

      - name: Send
        run: |
          mailato send \
            --to recipient@example.com \
            --subject "CI results" \
            --body-file body.txt \
            --file out/result.txt \
            --json \
            --yes
```

## Notes

- Do not print secrets.
- Prefer `--dry-run-json` before a real send.
- Use `--allow-domain`, `--allow-extension`, and `--max-recipients` for CI guardrails.
- Keep CI recipients narrow until the workflow is trusted.
