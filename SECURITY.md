# Security Policy

## Supported Versions

Only the latest release on the `main` branch (and current nightly builds) receive security updates. There are no long-term-support branches.

| Version | Supported |
| --- | --- |
| Latest (`main` / current release) | Yes |
| Older releases | No |

## Reporting a Vulnerability

Do **not** open a public GitHub issue, pull request, or discussion for suspected security vulnerabilities.

Instead, report security issues privately via plain-text email (in English) to:

- **Security contact:** `security@indi-allsky.org`

### What to Include

Keep reports concise and include:

- A description of the vulnerability and its realistic impact.
- Affected version or commit SHA and system/OS details.
- Steps to reproduce or a minimal proof of concept.
- Whether the issue was **actually reproduced on a running instance** (and how), or whether it is based on source review alone.
- Any relevant configuration details with secrets, API keys, and passwords removed.

Please avoid sending HTML emails or more than three reports at once.

### Automated and AI-Generated Reports

Unreviewed output from automated scanners or language models that has not been manually verified against a current version may be closed without response so maintainers can focus on genuine issues.

## What to Expect

Maintainers are volunteers working in their spare time, so timelines are best-effort rather than guaranteed:

- **Acknowledgement:** We aim to acknowledge receipt within **7 days**.
- **Assessment & Fix:** We will investigate, confirm reproducibility, and coordinate a fix before public disclosure.
- **Coordinated Disclosure:** Please allow **90 days** from your initial report before publishing vulnerability details so users have time to update. If a fix ships sooner, we will let you know.
- **Credit:** Let us know in your report if you would like to be credited in the release notes or advisory.

## CVE Coordination

Please coordinate with us at `security@indi-allsky.org` **before** requesting a CVE identifier. If a CVE ID has already been requested or assigned, include it and the assigning CNA in your first email.

## Third-Party and Upstream Dependencies

Vulnerabilities in external components belong to their upstream projects. Please report them directly upstream (and do not request duplicate CVEs against `indi-allsky`):

- **INDI drivers and core:** [indilib/indi](https://github.com/indilib/indi) or [indilib/indi-3rdparty](https://github.com/indilib/indi-3rdparty)
- **Web framework / OS packages / other Python libraries:** their respective upstream maintainers

If you are unsure whether an issue belongs to `indi-allsky` or an upstream dependency, feel free to email us first.

## Scope and Threat Model

- **Trusted administrators:** Users who can edit `/etc/indi-allsky/flask.json`, run `setup.sh`, or hold `admin` privileges in the web UI are trusted with host-level configuration. Issues that require existing local administrator access or physical access to the camera host are generally out of scope unless they enable unintended privilege escalation or authentication bypass.
- **Testing boundaries:** Do not test against third-party or production `indi-allsky` instances you do not own, and avoid denial-of-service, brute-force, or disruptive testing.

## Bug Bounty Program

`indi-allsky` does **not** operate a bug bounty program and does not offer financial compensation for vulnerability reports.
