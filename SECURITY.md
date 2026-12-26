# Security Policy

## Supported Branch

Security fixes are maintained on the `main` branch.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security-sensitive findings.

Preferred reporting process:

1. Use **GitHub Private Vulnerability Reporting** on the repository (`Security → Advisories → Report a vulnerability`), if enabled.
2. If private vulnerability reporting is unavailable, contact the maintainer directly out of band.
3. Include a clear impact summary, affected component, reproduction steps, and suggested mitigation.

## Security Scope

Examples of security-relevant areas in **BormoStudio**:

- **MCP Server (`studio/mcp/server.py`)**: path-traversal bypasses, unauthorized file reads/writes outside allowed project directories.
- **Binary & Module Installer (`studio/modules/`)**: SHA-256 verification bypass, unsafe archive extraction, arbitrary command execution.
- **FFmpeg / Subprocess Invocation (`studio/stages/`, `studio/reels/`)**: command injection via crafted filenames, metadata tags, or YouTube URLs.
- **Subtitle Editor & Web Assets (`studio/resources/subtitle_editor/`)**: XSS or local file disclosure.
- **Watch Folder Daemon (`bstudio watch`)**: symlink attacks or unbounded resource exhaustion.

## Sensitive Data Handling

- Never include API keys (Pexels/Pixabay/HuggingFace tokens), private media links, or personal data in public reports.
- Redact local usernames and paths when sharing `bstudio doctor` or stage logs.

## Response Guidelines

- Reports are acknowledged promptly.
- Public disclosure will be coordinated only after a fix or mitigation is available.
