# Flight Radar Project Handbook

This documentation pack is the working reference for the Flight Radar project.

## What Flight Radar is

Flight Radar is planned as a low cost, multi agent international flight deal monitoring system. It searches supported fare sources, stores timestamped fare observations, validates itinerary data, evaluates opportunities, and sends qualified Telegram alerts.

The architecture is an Orchestrator coordinating eight specialist agents. The project uses deterministic Python services for predictable work and reserves AI reasoning for tasks where it provides measurable value.

## Start here

1. [Requirements](REQUIREMENTS.md)
2. [Current implementation status](CURRENT_STATUS.md)
3. [Runtime agents](RUNTIME_AGENTS.md)
4. [Architecture](ARCHITECTURE.md)
5. [Runtime workflow](WORKFLOW.md)
6. [Development steps](IMPLEMENTATION_STEPS.md)
7. [Tools and technologies](TOOLS_AND_TECHNOLOGIES.md)
8. [Project structure](PROJECT_STRUCTURE.md)
9. [Database and data model](DATABASE_AND_DATA.md)
10. [API and provider integrations](API_INTEGRATIONS.md)
11. [Testing and quality](TESTING_AND_QUALITY.md)
12. [Deployment and operations](DEPLOYMENT_AND_OPERATIONS.md)
13. [Engineering decisions](DECISIONS_AND_ASSUMPTIONS.md)
14. [GitHub Actions CI workflow](GITHUB_ACTIONS_CI.yml)

## Status language

The documents distinguish four states:

1. **Implemented and verified** means code or database behavior exists and has been checked.
2. **Implemented, local or uncommitted** means it exists in the current Codespaces working tree according to the latest project handoff, but must not be assumed to exist on GitHub `main`.
3. **Planned** means agreed design, not working code.
4. **Proposed** means a recommendation that still needs a decision.

## Important repository note

The latest Airport Agent work was reported in the local Codespaces workspace and was not yet committed at the last known checkpoint. The GitHub default branch may therefore be behind the local workspace. Always compare `git status`, `git log`, and the current branch before treating this handbook as proof of the remote repository state.

## Core engineering rule

Do not describe a provider, agent, alert, or end to end workflow as operational until its implementation, tests, and required live verification are complete.
