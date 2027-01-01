# Contributing to `indi-allsky`

Thank you for contributing to `indi-allsky`. Maintainer time is limited, so pull requests must meet the standards below before they will be reviewed.

## AI Tools and Automated Agents

AI tools are permitted as coding assistants, provided a human remains responsible for the contribution.

- **No autonomous agents:** Do not use AI agents or bots to open pull requests, post comments, or respond to review feedback on your behalf. Maintainers review and discuss changes with human contributors, not their agents.
- **No unverified AI output:** Pull requests based solely on static analysis, automated scanners, or unreviewed LLM output will be closed without review.
- **Ownership and disclosure:** You must understand every line you submit and briefly disclose any AI tools that meaningfully assisted with the change.

## Testing Requirements

Changes must be verified in a real, working `indi-allsky` environment before submitting a pull request.

- **Use real project dependencies:** Install the project's actual dependencies and run tests with the standard repository configuration. Do not substitute fake modules, bypass `conftest.py`, or mock around packages missing from your environment.
- **Bug fixes:** Reproduce the issue before applying the fix, and verify the issue is resolved afterward.
- **Hardware, camera, and sensor changes:** Verify on the relevant hardware whenever possible. If hardware is unavailable, explain why and describe how you tested against a running instance.
- **Web UI changes:** Verify in a browser against a running instance and include screenshots when layout or behavior changes.

## Pull Request Guidelines

- Keep each pull request focused on a single bug fix or feature. Avoid unrelated refactors or formatting churn.
- Add or update targeted automated tests under `tests/` matching the repository layout.
- Ensure CI passes across all supported Python versions and resolve merge conflicts promptly.
- Do not submit speculative changes for theoretical issues that have not been reproduced.

## Security Issues

Do **not** open a public issue or pull request for suspected security vulnerabilities. Follow [SECURITY.md](SECURITY.md) instead.

## Review Expectations

Maintainers may close pull requests without review if they:

- Are submitted or managed by an autonomous AI agent.
- Rely solely on static analysis or workarounds for missing dependencies.
- Lack reproduction steps or real-world verification.
- Remain in a failing or conflicting state for an extended period.
