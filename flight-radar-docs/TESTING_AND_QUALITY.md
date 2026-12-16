# Testing and Quality

## 1. Test philosophy

Business logic should be testable without paid provider calls, real Telegram sends, or production data mutation.

## 2. Main commands

```bash
python -m pytest -q
python -m compileall -q app scripts tests
git diff --check
```

Database health check, where credentials are configured:

```bash
python -m app.database.health_check
```

Planning-only dry scan:

```bash
python -m app.services.scan_engine
```

The dry scan writes a scan record and reads active routes. It does not call flight providers.

## 3. Current test coverage

The last known verified test run before the latest pagination test addition reported 45 passing tests. The pagination tests were then proposed for addition to `tests/test_airport_repository.py`; their execution result was not yet confirmed in the project handoff.

Known test modules cover:

1. Agent framework.
2. Airport Agent lookup behavior.
3. Airport repository behavior.
4. Airport geographic calculations.
5. Airport catalogue importer.

Always run the current local test suite. Do not rely on a historical test count.

## 4. Required test types

### Unit tests

Test pure functions such as distance calculation, date planning, classification, normalization, validation, deal scoring, and deduplication.

### Repository tests

Use fake Supabase clients to verify filters, pagination, ordering, and result handling.

### Provider adapter tests

Mock HTTP responses. Cover successful responses, malformed payloads, timeouts, rate limits, authentication failures, and empty results.

### Agent tests

Test success, failure, invalid input, missing context, and output contract.

### Orchestrator tests

Test order, shared context, lifecycle events, exceptions, and stop-on-failure behavior.

### Integration tests

Use controlled test resources. Never use paid provider calls or send real alerts in ordinary CI.

## 5. Definition of done

A feature is not complete merely because the code imports.

1. Inputs and outputs are defined.
2. Error behavior is explicit.
3. Tests cover normal and failure paths.
4. No secret is exposed.
5. Documentation is updated.
6. Existing tests pass.
7. `git diff --check` passes.
8. The Git diff contains only intended changes.
9. Any external side effect is disabled by default.
10. Completion claims match verified behavior.
