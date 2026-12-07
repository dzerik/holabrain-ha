# Repository Guidelines

## Project Structure & Module Organization

- `custom_components/holabrain/` contains the Home Assistant integration; `registry.py` declares appliance entities.
- Its `aiodollin/` subpackage is the standalone async cloud client. Keep it free of Home Assistant imports; implement cloud functionality here before wiring platforms.
- `www/`, `brand/`, and `translations/` within the integration contain frontend modules, images, and localized strings. The frontend needs no build step.
- `tests/aiodollin/` covers the client; other `tests/` modules cover integration behavior. `docs/` holds user documentation; `scripts/` contains maintenance utilities.

Read `CLAUDE.md` for architectural invariants and `CONTRIBUTING.md` before adding appliance categories.

## Build, Test, and Development Commands

Use Python 3.12+; CI runs Python 3.13. From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements_test.txt                 # Development dependencies, including HA
pytest                                              # Full suite with coverage
pytest --no-cov tests/aiodollin                      # Client tests only
pytest tests/aiodollin/test_no_ha_imports.py --no-cov  # Architectural isolation check
ruff check custom_components tests scripts           # CI lint checks
python scripts/check_translations.py                 # Translation consistency
```

For manual testing, copy or symlink `custom_components/holabrain` into Home Assistant's `config/custom_components/` and restart.

## Coding Style & Naming Conventions

Use four-space Python indentation, 100-character lines, and type hints on public signatures. Use `snake_case` for functions/modules, `UPPER_SNAKE_CASE` for constants, and `Holabrain`-prefixed entity classes. Ruff handles linting and import order. Formatting is optional; restrict formatting to touched code.

## Testing Guidelines

Name files `test_*.py` and functions `test_*`. Use pytest, `pytest-homeassistant-custom-component`, and `respx` for client HTTP mocks. Client tests must remain independent of Home Assistant fixtures. Keep tests offline with synthetic identifiers. Cover capability gating, malformed responses, session takeover, and push/poll regressions. Coverage is diagnostic; no minimum percentage is enforced.

## Commit & Pull Request Guidelines

Follow existing Conventional Commits, e.g. `fix(coordinator): preserve state during session takeover`. Every commit must bump both `pyproject.toml` and `custom_components/holabrain/manifest.json`: patch for fixes/docs/tests, minor for features, major for breaking changes.

Target `main`, complete `.github/PULL_REQUEST_TEMPLATE.md`, link relevant issues, and describe verification. Appliance mappings need diagnostic provenance and an honest hardware-testing status. Require green CI; add user-visible changes under `CHANGELOG.md`'s `Unreleased` section.

## Localization & Security

Mirror `strings.json` changes into all five translations (`en`, `ru`, `be`, `kk`, `uz`) and update `icons.json`. Keep credentials and real appliance identifiers out of code, fixtures, and commits. Follow `SECURITY.md` for vulnerability reports.
