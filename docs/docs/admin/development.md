---
id: development
title: Local development, testing & quality assurance
sidebar_label: Local dev & testing
sidebar_position: 5
---

# Local development & quality assurance <span className="wip-badge">WIP</span>

This guide covers running LITEfile locally, running test suites (Pytest and Playwright), type checking, and code formatting.

---

## 1. Local setup with Astral `uv`

LITEfile requires Python 3.12 or newer and Astral `uv`. Use Python 3.12 for a
fresh install so the locked ONNX Runtime dependency has a matching wheel.
On macOS, install uv with `brew install uv`. To install Python 3.12 through
uv, run `uv python install 3.12`.

From the repository root, start Django and verify that the sign-in page loads:

```bash
UV_PYTHON=3.12 ./run_all.sh --no-docker --no-worker --no-code-index
```

Open `http://127.0.0.1:8000/choose-jurisdiction`, select a state, and open its
sign-in page. You can also make a direct `GET` to a state page such as
`http://127.0.0.1:8000/jurisdiction/illinois/login/` and expect HTTP 200.
Opening the page requires no external credentials. Submitting the sign-in
form contacts the configured court service.

To start manually, change to `efile_app/` from the repository root. Run all
`uv sync`, `uv run`, and Django commands below from that directory:

```bash
cd efile_app
test -f .env || cp -n .env.example .env
uv sync --python 3.12 --locked --group dev
uv run python manage.py migrate --noinput
uv run python manage.py runserver 127.0.0.1:8000
```

The sample's blank `DATABASE_URL` selects `efile_app/db.sqlite3`. If your copy
has the old PostgreSQL placeholder, development settings warn and use SQLite.
Clear the placeholder to dismiss the warning. Keep any database URL you set
for a database you use. Exported settings take precedence over `efile_app/.env`.

For local document uploads, start LocalStack through Docker. The native app
uses `http://127.0.0.1:4566` and dummy `test` credentials. Compose injects a
container SQLite path and `http://localstack:4566` into its app containers.
Run Compose from the repository root and set its interpolation variables
(such as `EFSP_TEST_DOCUMENT_URL`) in the shell or the root `.env`. Django
reads `efile_app/.env` for app settings that the container environment omits.

For court integration, use the test proxy's `SUFFOLK_EFILE_API_KEY` and a Tyler
test account. Supply `TESTS_TYLER_USERNAME` and `TESTS_TYLER_PASSWORD` for live
integration tests. To build the code index in its default mode, configure a
read-only `EFSP_CODES_DATABASE_URL` for the test proxy. Extraction and document
conversion use credentials for their configured providers when needed. Use AWS
credentials for uploads to AWS S3.

---

## 2. Running automated tests

### Pytest (unit & integration tests)
```bash
# Run the sign-in smoke test without external services
uv run pytest -q efile/tests/test_smoke.py

# Run efile app tests only
uv run pytest efile/ -q

# Run with test coverage report
uv run pytest --cov=efile --cov-report=term-missing
```

### Playwright (end-to-end filing matrix tests)
Playwright tests in `efile_app/tests/` cover new- and existing-case paths, conditional details, document review and correction detours. Synthetic browser tests use local court/storage fixtures; the opt-in filing matrix exercises the Tyler test EFSP. A browser test pass does not establish live-court acceptance or release signoff.

```bash
cd efile_app
npm install
npx playwright install

# Run the complete reorganized filing matrix spec in Tyler test environment
RUN_FILING_MATRIX=1 npx playwright test tests/reorganized-filing-matrix.spec.js
```

---

## 3. Code formatting & type checking

LITEfile enforces high code quality through Ruff and Ty:

```bash
# Run Ruff linting and auto-formatting
uv run ruff check .
uv run ruff format .

# Run Ty type checking
uv run ty check

# Run pre-commit hooks
uv run pre-commit run --all-files
```
