# Flight Radar Development Workflows

## 1. Feature development

1. Inspect existing code and database schema.
2. Identify the owning module and agent.
3. Define inputs, outputs, and failure behavior.
4. Define tests before or alongside implementation.
5. Implement the smallest useful change.
6. Run automated tests.
7. Update relevant documentation.
8. Review the Git diff before committing.

## 2. Runtime agent development

For each agent:

1. Define its single primary responsibility.
2. Define required context fields.
3. Define its output contract.
4. Define validation and error behavior.
5. Implement it using BaseAgent.
6. Register it through AgentRegistry.
7. Test success, failure, and invalid input cases.
8. Integrate it through the Orchestrator only after isolated tests pass.

## 3. Provider integration

1. Inspect the provider documentation and actual response format.
2. Confirm authentication and request limits.
3. Implement a dedicated provider adapter.
4. Normalize provider responses.
5. Handle timeouts, rate limits, and malformed responses.
6. Reserve quota before making requests.
7. Test using fixtures or mocked HTTP responses.
8. Keep live provider execution disabled until explicitly approved.

## 4. Database changes

1. Inspect the existing schema and dependent application code.
2. Write a new versioned SQL migration.
3. Review constraints, indexes, and access policies.
4. Apply the migration to the intended Supabase project.
5. Verify the resulting schema.
6. Update database access functions.
7. Add tests for the changed behavior.

## 5. Test workflow

Run:

    python -m pytest -q

For database connectivity:

    python -m app.database.health_check

For the planning only scan:

    python -m app.services.scan_engine

Do not run live provider calls as part of ordinary automated tests.

## 6. Git workflow

Before committing:

    git status --short
    git diff --check
    git diff

After tests pass, stage only intended files.

Never stage .env or credentials.

## 7. Operational workflow

1. Start with dry run.
2. Verify route planning.
3. Verify provider quota behavior.
4. Verify normalized fare observations.
5. Verify validation and deal evaluation.
6. Verify alert formatting without sending.
7. Enable live alerts only after explicit configuration.
