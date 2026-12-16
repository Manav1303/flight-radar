# Deployment and Operations

## 1. Current development environment

The project is developed in GitHub Codespaces using a Python virtual environment. The repository is hosted on GitHub. Supabase provides the hosted database.

The current GitHub Actions workflow runs on pushes and pull requests targeting `main`.

## 2. Current CI workflow

The existing `.github/workflows/ci.yml`:

1. Checks out the repository.
2. Sets up Python 3.14.
3. Installs `requirements.txt`.
4. Installs pytest.
5. Compiles `app`, `scripts`, and `tests`.
6. Runs `python -m pytest -q`.

It does not currently deploy the application, schedule scans, call flight providers, or send Telegram alerts.

## 3. Environment setup

1. Create or open the Codespace.
2. Create and activate `.venv`.
3. Install dependencies from `requirements.txt`.
4. Copy `.env.example` to `.env`.
5. Add Supabase credentials to the local environment.
6. Add provider credentials only when the corresponding adapter is ready.
7. Never commit `.env`.

Example:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
```

## 4. Safe operating modes

### Development dry run

Default mode. It can inspect routes and create scan records without provider API requests.

### Provider test mode

Use provider test credentials and mocked tests where possible. Confirm quotas and endpoint semantics.

### Live fare scan

Must require explicit configuration, quota reservation, bounded search volume, and provider error handling.

### Live notification mode

Must require explicit configuration. Never enable in automated tests.

## 5. Scheduling recommendation

Do not deploy hourly scans until the query plan and provider economics are understood.

First measure:

1. Number of monitored routes.
2. Number of alternate airport combinations.
3. Number of date pairs.
4. Number of providers.
5. Requests per search.
6. Provider quota and cost.
7. Cache hit rate.
8. Expected monthly spend.

Then select an appropriate scheduler or worker. A bounded worker (`python -m app.worker --mode dry`) and conservative daily workflow (`.github/workflows/scheduled_scan.yml` at `06:15 UTC`) are implemented with `ENABLE_LIVE_PROVIDERS=false` and `ENABLE_LIVE_ALERTS=false` kill switches by default, alongside `estimate_scan_cost()` (`--estimate-only`) and `ScanRunRepository` overlap locking.

## 6. Operational safeguards

1. Prevent overlapping scans unless explicitly supported.
2. Use UTC timestamps.
3. Log scan IDs and provider request IDs.
4. Avoid logging credentials or full sensitive headers.
5. Apply bounded retries with backoff.
6. Record provider quota consumption.
7. Preserve failed scan details.
8. Alert on repeated provider or database failures.
9. Keep database backups and migration history.
10. Make live execution easy to disable.
