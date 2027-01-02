# Security Policy

## Reporting a Vulnerability

Please report security vulnerabilities privately through GitHub's **Private Vulnerability Reporting** on this repository:

- **Security tab → Advisories → Report a vulnerability**

Alternatively, email the operator security contact at `info@mldynamic.com` (Grievance Officer: `rishi@mldynamic.com`).

Please do **not** open public GitHub issues for security bugs, leaked credentials, or billing bypasses.

## Secret Hygiene

- Never commit live API keys, service account JSON files, or signing keystores.
- GitHub Secret Scanning, Push Protection, and Gitleaks CI checks are enabled on this repository.
- Any credential ever committed to a public history must be revoked and rotated immediately.
