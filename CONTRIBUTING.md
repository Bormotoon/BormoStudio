# Contributing to BormoStudio

Thank you for your interest in contributing to **BormoStudio**! Every bug report, documentation improvement, translation, and pull request helps make local video & podcast production better for everyone.

## Ways to Contribute

- **Report bugs** using the [Bug Report](.github/ISSUE_TEMPLATE/bug_report.yml) form with `bstudio doctor` output and minimal reproduction steps.
- **Suggest features or presets** via the [Feature Request](.github/ISSUE_TEMPLATE/feature_request.yml) form.
- **Improve documentation & translations** (`README.md`, `docs/USAGE.md`, `studio/slint_gui/i18n.py`).
- **Submit code**: new pipeline improvements, NLE export fixes, caption presets, or tests.

## Development Setup

```bash
git clone https://github.com/Bormotoon/BormoStudio.git
cd BormoStudio
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,whisper]"
```

Verify your environment:

```bash
bstudio doctor
```

## Code Quality & Checks

Before opening a pull request, please make sure all local checks pass:

```bash
# 1. Linting & formatting
ruff check studio tests tools

# 2. Strict static typing (CI runs Python 3.12)
mypy studio tools

# 3. Full test suite (1054+ tests)
SLINT_BACKEND=winit-software python -m pytest -q
```

## Architectural Principles

Please keep these core invariants intact:

1. **Source immutability** — user source media files are never modified in place. All working artifacts live inside `<project>/_studio/` and final exports in `READY/`.
2. **Deterministic caching** — every stage computes a content/settings fingerprint; unrelated changes must not invalidate upstream caches.
3. **Headless core** — pipeline logic in `studio/core/`, `studio/stages/`, `studio/reels/`, and `studio/vision/` must never depend on GUI imports (`studio/slint_gui/`).
4. **Offline-first & privacy** — no telemetry, no silent cloud uploads; optional stock/YouTube features remain strictly opt-in.
5. **Cross-platform parity** — keep Python 3.10–3.13 CLI compatibility (Slint GUI requires Python 3.12+) and avoid OS-specific assumptions without fallbacks.

## Commit & PR Guidelines

- Follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat(reels): ...`, `fix(audio): ...`, `docs(readme): ...`).
- Keep pull requests focused on a single topic and include unit tests for new behavior or bug fixes.
- Update `CHANGELOG.md` under `[Unreleased]` for user-visible changes.
- Before large architectural changes, open an Issue first to discuss the design.

## Code of Conduct

All contributors are expected to follow our [Code of Conduct](CODE_OF_CONDUCT.md).
