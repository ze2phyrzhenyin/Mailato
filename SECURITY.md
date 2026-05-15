# Security Policy

## Supported Versions

Mailato is pre-`1.0`. Security fixes are applied to the latest version on the
default branch.

## Reporting a Vulnerability

Please do not open a public issue for vulnerabilities involving secrets,
credential handling, or unintended email disclosure.

Report privately by email:

```text
security@zhaoyang.fr
```

If that address is unavailable, use a private GitHub security advisory after
the repository is published.

## Secret Handling Principles

- `RESEND_API_KEY` must come from the environment or a local secret store.
- The macOS setup helper stores the API key in Keychain, not in `~/.zshrc`.
- Logs must not contain API keys, email bodies, attachment contents, or Bcc addresses.
- Examples should use placeholder recipients and senders.
