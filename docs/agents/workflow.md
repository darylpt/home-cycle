# Development completion workflow

Apply this procedure to scoped HomeCycle changes whether the agent starts here or through Household Assistant. The shared [project-wide completion rules](../../../household-assistant/docs/agent-workflow-decision.md#project-wide-completion-gates) govern review, browser timing, fast hooks and local commits; product rules and integration release gates remain authoritative in this repository.

The [local OMP role map](../../.omp/config.yml) follows the shared [model policy](../../../household-assistant/docs/agent-workflow-decision.md#model-policy): Luna for default/planning and routine review, DeepSeek for task/smol/commit/tiny, and Sol for slow/advisor selection. Default, task and slow request high effort; passive advising remains disabled and Sol consultation is on demand. Other model roles remain automatic. Project-local roles do not switch an existing session; use `omp --model openai-codex/gpt-6-luna:high` for a fresh explicit lead. Existing custom skill paths and unrelated inherited settings are preserved.

## Implement, review and verify

Before implementation, identify the affected behavior, acceptance criteria, writable scope and existing checks. Preserve unrelated work and use isolated users/data. Non-trivial application changes require an independent review; resolve findings before claiming completion. The lead owns integrated checks and Git operations, not the reviewer or a read-only planner.

For domain changes, run the relevant Django tests through the repository's test runner. Before source edits, discover the current test configuration instead of inventing a command. Database-backed checks use the Django test database or a disposable database, never the household's development database.

## Browser changes

Forms, templates, styling, navigation, authentication, PWA behavior and backend changes with a browser-visible effect require targeted Playwright coverage after implementation/review fixes settle and before the affected checkpoint commit. Use desktop and narrow-phone Chromium views, expanding to household isolation, invitations, duplicate/stale completion submissions, archive/restore and other dependent journeys when those contracts change.

The existing browser suite is documented in [README.md](../../README.md#browser-tests):

```sh
.venv/bin/python manage.py test households.tests.test_e2e
```

Install required browsers only as part of explicit environment setup; the documented Chromium installation command is `.venv/bin/playwright install chromium`. A declared dependency or test file does not establish that browsers are installed or tests passed.

After a relevant fix, repeat the affected browser journey and any invalidated checks. Do not run the full browser suite after every edit. Before a separately authorized merge/release, run the broader existing suite and required supported-browser coverage; report missing browsers or device evidence rather than implying Chromium proves Firefox, WebKit or installed-phone behavior. Screenshots alone are not acceptance: assert visible results, reload/persisted outcomes and error/refusal paths. Keep failure artifacts temporary or ignored.

Documentation/configuration-only changes require their relevant checks, not an application browser run. Browser tests complement domain and concurrency checks; they do not replace them.

## Hooks and local commits

After review, required checks and documentation pass, the lead makes a scoped local feature/checkpoint commit under AGENTS.md's standing authorization. Keep large work in working logical checkpoints. Inspect the index, stage only task-owned paths or hunks, preserve unrelated staged/unstaged work and report ambiguous ownership instead of sweeping it into a commit. Honor existing hooks; do not bypass failures or rewrite history, push, merge or deploy without separate authorization.

Fast staged-file pre-commit hooks, if configured and installed, run at commit time after the feature gates. Keep the full Django and Playwright suites outside the hook. Inspect hook-made corrections and repeat any affected verification. This workflow policy does not install the Python pre-commit framework, create its configuration, adopt a formatter or activate hooks. Never claim an uninstalled hook is protecting commits.

Report actual commands/harnesses, isolated setup, browser/viewports, observed outcomes, omitted coverage and commit SHA/subject or the exact commit blocker. Missing Git-baseline approval does not by itself block otherwise approved implementation or isolated verification.
