# LITEfile

A minimal Django app for form submission and review. The Django project lives under `efile_app/` with settings in `efile_app/efile/`.

## Quick start

LITEfile requires Python 3.12 or newer and Astral `uv`. Use Python 3.12 for a
fresh install so the locked ONNX Runtime dependency has a matching wheel.
On macOS, install uv with `brew install uv` or use the installer below. To
install Python 3.12 through uv, run `uv python install 3.12`.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### Check that the sign-in page loads

From the repository root, run:

```bash
UV_PYTHON=3.12 ./run_all.sh --no-docker --no-worker --no-code-index
```

Open http://127.0.0.1:8000/choose-jurisdiction, select a state, and open its
sign-in page. For a direct HTTP check, run this in a second terminal and
expect `200`:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/jurisdiction/illinois/login/
```

The launcher syncs `efile_app/.venv`, copies `efile_app/.env.example` if the
app's `.env` is missing, and applies migrations to the configured database
(SQLite by default). Opening the sign-in page requires no Docker, workers, or
external credentials. Stop at the page for this check. Submitting the form
contacts the configured court service.

### Run the same check manually

Start at the repository root. Run `uv sync`, `uv run`, and Django commands from
`efile_app/`, where `pyproject.toml`, `uv.lock`, and `manage.py` live:

```bash
cd efile_app
test -f .env || cp -n .env.example .env
uv sync --python 3.12 --locked --group dev
uv run python manage.py migrate --noinput
uv run python manage.py runserver 127.0.0.1:8000
```

The sample leaves `DATABASE_URL` blank to select `efile_app/db.sqlite3`. If
you copied the old PostgreSQL placeholder, development settings warn and use
SQLite. Clear the placeholder in your app's `.env` to dismiss the warning.
If you configured a database yourself, Django uses that URL. Variables
already exported in your shell take precedence over `efile_app/.env`.

To run Django without `uv run` after syncing, activate the virtual environment
from `efile_app/`. Use `source .venv/bin/activate` on macOS or Linux, or
`.venv\Scripts\Activate.ps1` in PowerShell.

### Run local integrations

From the repository root, `./run_all.sh` also tries to start LocalStack in
Docker and starts workers for document extraction and filing code search.
Run `./run_all.sh --help` for options. The native app uses
`http://127.0.0.1:4566` for LocalStack with dummy `test` credentials. Compose
gives its app containers their own SQLite path and uses
`http://localstack:4566` on the Docker network. For Compose interpolation
(such as `EFSP_TEST_DOCUMENT_URL`), use the shell or the repository-root
`.env` when running Compose from the root. Django reads `efile_app/.env`
inside the container and gives the container environment precedence.
If your older `efile_app/.env` uses `http://localstack:4566`, set
`AWS_S3_ENDPOINT_URL=http://127.0.0.1:4566` for native uploads.

Provide credentials only for the integration you're using:

- **Court sign-in and integration tests** require the test proxy's
  `SUFFOLK_EFILE_API_KEY` and a Tyler test account. For automated tests, set
  `TESTS_TYLER_USERNAME` and `TESTS_TYLER_PASSWORD`.
- **Filing code search** needs a read-only `EFSP_CODES_DATABASE_URL` for the
  test proxy's codes database in the default sync mode. Search becomes
  available after the first successful sync.
- **Document storage** uses the dummy keys with LocalStack. Use AWS
  credentials and remove `AWS_S3_ENDPOINT_URL` to use an AWS S3 bucket.
- **Document processing** uses credentials for the configured extraction
  provider (such as `OPENAI_API_KEY`) and Gotenberg credentials if the
  conversion server requires them.

See [testing help](testing/README.md) for integration setup.

## Optional

- __Create an admin user__
  - Set `LITEFILE_STAFF_BOOTSTRAP_USERNAME` and a unique
    `LITEFILE_STAFF_BOOTSTRAP_PASSWORD` through your shell or secret manager, then:
    ```bash
    cd efile_app
    uv run python manage.py bootstrap_staff
    ```
  Store the generated TOTP setup URI in your password manager. Alternatively,
  supply its Base32 secret using `LITEFILE_STAFF_BOOTSTRAP_TOTP_SECRET`.
  With the default private path, open http://127.0.0.1:8000/staff-7c83f0a2/.
  Every staff role requires a local password and TOTP, including superusers.
  See the [staff setup and local demo runbook](docs/developer-notes/staff-privacy-and-analytics.md)
  for local sample data, deployment switches, and recovery.

- __Static files__
  During development, static files are served automatically. No `collectstatic` is needed.

## Connecting to AWS S3

The application uses AWS S3 for document storage and file uploads. Follow these steps to set up your S3 bucket:

### 1. Create an S3 bucket

- Log into the AWS Console and navigate to S3
- Create a new bucket (e.g., `litefile-your-suffix`)
- Choose a region and set `AWS_S3_REGION_NAME` to that same region.
- Keep all four "Block public access" settings enabled. Use "Bucket owner enforced" object ownership and do not grant object ACLs.
- Tags can be created to help track ownership of resources and is useful for cost tracking, environment tracking, etc.
- Use the default S3 managed encryption unless you also grant the app access to a customer-managed KMS key.

### 2. Create IAM user and permissions

Create an IAM principal for the application with this policy, replacing `YOUR-BUCKET-NAME`. The app uploads, downloads, and deletes documents under `efile-documents/`; its S3 connection check lists only that prefix. A public bucket policy is not needed for presigned URLs.

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "ListDocumentsForConnectionCheck",
            "Effect": "Allow",
            "Action": "s3:ListBucket",
            "Resource": "arn:aws:s3:::YOUR-BUCKET-NAME",
            "Condition": {"StringLike": {"s3:prefix": "efile-documents/*"}}
        },
        {
            "Sid": "ManageDocuments",
            "Effect": "Allow",
            "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
            "Resource": "arn:aws:s3:::YOUR-BUCKET-NAME/efile-documents/*"
        }
    ]
}
```

### 3. Configure environment variables

If you haven't created the app's environment file, copy the example from the repository root:

```bash
cp -n efile_app/.env.example efile_app/.env
```

Edit `efile_app/.env` with your AWS credentials. Remove the `AWS_S3_ENDPOINT_URL` line when using AWS.

```bash
# AWS S3 configuration
AWS_ACCESS_KEY_ID = "your-aws-access-key-id-here"
AWS_SECRET_ACCESS_KEY = "your-aws-secret-access-key-here"
# Set AWS_SESSION_TOKEN too when using temporary credentials.
AWS_S3_BUCKET_NAME = "your-bucket-name-here"
AWS_S3_REGION_NAME = "your-bucket-region"
```

LITEfile generates time-limited presigned URLs that the e-file proxy can retrieve with an ordinary HTTP GET. The signing principal needs `s3:GetObject`, but the bucket does not need public access or CORS for this server-to-server download. For an existing bucket, remove any `PublicReadGetObject` statement and confirm all four public access blocks are enabled. Check that an unsigned object URL returns 403 while a fresh presigned URL downloads the file. Do not paste presigned URLs into issue reports or logs; they grant access until they expire.

## Development dependencies and Ruff

Run these commands from `efile_app/`. Ruff is configured in `pyproject.toml` under `[tool.ruff]`.

- __Using uv__
  - Install dev tools: 
    ```bash
    uv sync --group dev
    ```
  - Lint the codebase:
    ```bash
    uv run ruff check .
    uv run djlint .
    ```
  - Auto-format:
    ```bash
    uv run ruff format .
    ```
  - Auto-format HTML, JS, and CSS
    ```bash
    uv run djlint --reformat .
    uv run css-beautify -r efile/static/css/*.css
    uv run js-beautify -r efile/static/js/*.js
    ```

Notes: Ruff targets Python 3.10, line length 120, and excludes Django migrations (`**/migrations/*`).

## Testing

Pytest is configured via `pyproject.toml` to use `pytest-django`. Run these commands from `efile_app/`.

- __Install dev deps__ (once):
  ```bash
  uv sync --group dev
  ```

- __Run all tests__:
  ```bash
  uv run pytest -q
  ```

- __Select tests__:
  ```bash
  uv run pytest efile/ -q
  uv run pytest -k "login and not slow" -q
  uv run pytest efile/tests/test_smoke.py::test_login_page_renders -q
  ```

- __Speed tips__:
  ```bash
  uv run pytest --reuse-db -q            # keep the test DB between runs
  uv run pytest -n auto -q               # run in parallel (pytest-xdist)
  ```

- __Coverage__ (optional):
  ```bash
  uv run pytest --cov=efile --cov-report=term-missing
  ```

Notes:
- `DJANGO_SETTINGS_MODULE` is set to `efile.settings_dev` in `[tool.pytest.ini_options]`.
- Tests are discovered under `efile_app/`. An example smoke test lives at `efile_app/efile/tests/test_smoke.py`.

## End-to-end testing (Playwright)

Playwright tests are located in `efile_app/tests/` and provide browser-based testing of the complete user workflow. These are intended to be run manually and are not part of the CI/CD pipeline because they produce
side-effects (e.g. filing new cases in EFSP) and rely on external APIs (e.g. EFSP again). The tests stop short
of the document upload step as that would touch S3. We also wanted to avoid filing new cases into Tyler as part
of the current end-to-end testing.

### Setup

- __Install Playwright dependencies__ (one-time):
  ```bash
  cd efile_app
  npm install
  npx playwright install
  ```

- __Environment variables__: Create a `.env` file in the `efile_app/` directory with:
  ```bash
  # Tyler test-EFM login. The Python test suite reads the same two names.
  TESTS_TYLER_USERNAME=your_test_email@example.com
  TESTS_TYLER_PASSWORD=your_test_password
  E2E_TEST_BASE_URL=http://localhost:8000  # optional, defaults to localhost:8000
  ```

### Configuration

The Playwright configuration includes several important settings:

- **Global Setup**: Automatically loads environment variables and validates credentials before running tests
- **Timeout**: Extended to 10 minutes (600,000ms) to accommodate form filling and external API calls
- **Base URL**: Configured for `http://localhost:8000` (Django development server)
- **Retry Strategy**: 2 retries on CI, 0 retries locally
- **Parallel Execution**: Disabled on CI (1 worker) to avoid conflicts with external services
- **Browser**: Currently configured for Chromium only (Firefox and Safari commented out)

### Running tests

- __Start the Django server__ first:
  ```bash
  cd efile_app
  uv run python manage.py runserver
  ```

- __Run all Playwright tests__:
  ```bash
  cd efile_app
  npx playwright test
  ```

- __Run one spec__:
  ```bash
  cd efile_app
  npx playwright test tests/reorganized-filing-matrix.spec.js
  ```

- __Run with UI mode__ (interactive):
  ```bash
  cd efile_app
  npx playwright test --ui
  ```

- __Run in headed mode__ (see browser):
  ```bash
  cd efile_app
  npx playwright test --headed
  ```

**Note**: The global setup automatically validates your `.env` configuration before running tests. If environment variables are missing, tests will fail with a clear error message.

### Test architecture

The Playwright tests use a modular architecture with shared utilities:

- **`tests/setup.js`**: Global setup that loads environment variables and validates credentials before any tests run
- **`tests/test-utils.js`**: Shared utilities including `loginViaLogout()`, `loginViaLoginPage()`, and `getTestConfig()` functions
- **`playwright.config.js`**: Playwright configuration with global setup enabled, extended timeout, and CI-specific settings

#### Login utilities

The `test-utils.js` module provides two login methods:

- **`loginViaLogout(page, config)`**: Logs in via the `/logout` endpoint (ensures clean session) - this is the default
- **`loginViaLoginPage(page, config)`**: Logs in via the `/login` page
- **`loginUser(page, config)`**: Alias for `loginViaLogout()` for backward compatibility

### Available tests

- **`reorganized-filing-matrix.spec.js`**: Files one envelope per scenario through
  the whole workflow -- start a filing, upload a document, confirm the case codes,
  answer the people and fees screens, submit -- for both new cases and filings into
  an existing case, across a matrix of Illinois courts and case types.

It really files, in the Tyler test EFSP, so it is skipped unless you ask for it:

```bash
cd efile_app
RUN_FILING_MATRIX=1 npx playwright test tests/reorganized-filing-matrix.spec.js
```

Screenshots are saved to `screenshots/` directory and excluded from git via `.gitignore`.

## Type checking (Ty)

Ty (a Rust-based type checker) is configured in `pyproject.toml` under `[tool.ty.src]`.

- __Run a one-off check__:
  ```bash
  uv run ty check
  ```

- __Watch mode__ (re-run on changes):
  ```bash
  uv run ty watch
  ```

## Pre-commit hooks

Pre-commit hooks are configured in `.pre-commit-config.yaml` to run Ruff, JavaScript ESLint/SonarJS, Prettier, Bandit, and type checking on commits, plus tests on push.

- __Install pre-commit hooks__ (one-time setup):
  ```bash
  uv run pre-commit install
  uv run pre-commit install --hook-type pre-push
  ```

- __Run hooks manually__:
  ```bash
  uv run pre-commit run --all-files    # run all hooks on all files
  uv run pre-commit run pytest         # run just the pytest hook
  ```

**Note**: The pytest hook runs on `pre-push` stage to keep commits fast. If you skip the pre-push hook installation, tests won't run automatically before pushing.

## Project layout

- `efile_app/manage.py` — Django management script
- `efile_app/efile/settings.py` — Project settings (uses SQLite by default; DB file at `efile_app/db.sqlite3`)
- `efile_app/efile/urls.py` — URL routing
- `efile_app/efile/templates/` — HTML templates
- `efile_app/efile/static/` — Static assets

## Notes

- Default settings run with `DEBUG=True` and SQLite for local development.
