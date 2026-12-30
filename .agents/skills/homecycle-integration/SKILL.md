---
name: homecycle-integration
description: Implements, reviews, or verifies the planned Household Assistant integration in HomeCycle, including bearer-credential identity, active-task reads, completion creation, idempotent receipts, and operation lookup. Use when the request names the HomeCycle integration or cross-app completion writes; not for ordinary HomeCycle UI, task, calendar, or membership work.
---

# HomeCycle integration

HomeCycle owns the target side of the planned Household Assistant integration. This skill covers only HomeCycle's authenticated, target-owned interface and its verification. The bot, its retries, and its confirmation flow live in the Household Assistant repository.

**No route described in the integration documents exists merely because the contract describes it.** Reports and commits must label proposed behavior as proposed until a real request has been exercised.

The current approved contract is the source of truth. Read it again on every run. Route paths, payload fields, status codes, error codes, fingerprint rules, receipt columns, retention, and timezone handling must come from that contract at the time of the work, not from memory or from an older example.

## 1. Gate: prerequisite and approval

Do this before changing application code, migrations, or tests.

1. Read the current governing sources:
   - `AGENTS.md`, `README.md`, and `docs/agents/domain.md` in HomeCycle.
   - `../household-assistant/AGENTS.md`, `GLOSSARY.md`, `docs/implementation-plan.md`, `docs/integrations.md`, `docs/current-system-review.md`, `docs/security.md`, and `docs/acceptance.md`.
   - `../pantry-plan/docs/implementation-plan.md` and `../pantry-plan/docs/acceptance.md`.
2. Verify the Pantry Plan prerequisite. The standalone release must be complete, with recorded evidence against its release acceptance. A working local app, completed implementation milestones, or an unrun deployment checklist is not release completion.
3. Verify that the bot scope and target contract have been revisited and approved after that release. The current plan or a recorded decision must explicitly authorize resumed HomeCycle work, and the current HomeCycle contract must be approved for implementation; a plan that still defers the work with no separate approved scope fails this gate. An approval must be recorded in the repository or stated explicitly by the user; this skill's existence is not approval, and neither is an older contract written before the prerequisite was met.
4. Reconcile the current contract, plan, security rules, and acceptance criteria. If they disagree, stop and report the conflict rather than choosing one.

**Stop condition:** if the Pantry Plan release is not complete, if the current plan still defers this work, or if there is no approved current contract, stop before application changes. Report the exact gate, the source checked, and the missing evidence. Do not build a "minimal", "temporary", or "standalone" integration while the gate is closed.

## 2. Ground the work in current sources

- Read the approved integration contract and the current acceptance/security documents. Then inspect the relevant HomeCycle models, URL configuration, views, forms, settings, migrations, and tests. The integration contract owns routes, authentication, payloads, receipt semantics, errors, and timezone requirements. Do not reimplement those rules from memory.

## 3. Implement the target interface

1. Add only the HomeCycle-owned interface the approved contract requires. Derive the user and household from the bearer credential; never accept principal or household authority from request data.
2. Reuse HomeCycle's existing domain model and validation. Preserve the HTML session flows, completion attribution, uniqueness rules, and unrelated timezone behavior.
3. Keep each domain write and its success receipt atomic. Apply the contract's receipt lookup, replay, conflict, and error behavior exactly. Do not commit a domain write without its receipt.
4. Add the identity, task-read, completion-write, and operation-lookup routes only if they remain in the approved contract. Do not add extra APIs or UI.
5. Add tests for the contract's required boundary cases. Use the target's actual HTTP routing and isolated data, not direct helper calls alone.

## 4. Verify the public operation

From the HomeCycle repository root, run the affected Django tests through the documented command shape:

```sh
.venv/bin/python manage.py test households.tests.<integration-module>
```

Use the Django test client for HTTP-boundary coverage. Use `LiveServerTestCase` when the claim depends on real HTTP, concurrency, a fresh connection, or restart persistence. Never use `homecycle.sqlite3` or real household data for mutation checks.

Run the required cases from the current approved acceptance criteria. They include the applicable identity and household-scope checks, active-task and date rules, duplicate completion attribution, receipt replay/conflict, and operation lookup. Verify persisted domain rows and receipts as well as returned HTTP responses. Do not claim a route exists until the request has been exercised against the running implementation.

**Done when:** the scoped interface matches the approved contract, affected tests pass on isolated data, and the report separates exercised behavior from proposed behavior.

## Boundaries

- Work only in HomeCycle. The bot, its durable state, and its credential bindings belong to the Household Assistant repository.
- Do not scrape HTML, use session views as the integration API, or write to the database outside HomeCycle's application code.
- If the contract changes, re-read it and update implementation and tests in the same task.
- If the prerequisite or approval gate is not cleared, stop before app changes and report the exact missing evidence.

