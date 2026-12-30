# HomeCycle

HomeCycle is a shared-household progressive web app for seeing how long it has been since a care task was last done, and who optionally logged it.

## MVP behavior

- Create one household with individual accounts and equal member permissions.
- Set a recurring task with an explicit scheduling mode: interval scheduling uses an optional positive whole-day target interval to estimate a suggested date, while next-date scheduling lets you record an explicit follow-up date after each completion. Next-date tasks cannot retain a target interval; saving the task form clears any leftover target interval server-side, and the task form hides/disables the interval field progressively in the browser without requiring JavaScript. See elapsed time since the last completion in either mode.
- Classify a task with an optional household category and subcategory by typing a label or reusing one. Existing and unclassified tasks keep working.
- Record one date-only completion per task per calendar day, with optional member attribution, an optional date-only next date, and an optional plain-text note (blank allowed, max 2,000 characters after CRLF/CR line endings normalize to LF, surrounding whitespace trimmed). Next date is optional on next-date tasks (including backdated completions and future dates); it must be on or after the completion date (past/overdue next dates are allowed) and is hidden and ignored for normal interval tasks. Editing a historical completion on a switched-back interval task that still holds a non-null next date shows the field so it can be viewed, adjusted, cleared, or validated against a moved completion date. The latest completion governs the task’s active recorded next date; a blank next date clears the plan, and backdated completions or edits to older completions do not overwrite a newer plan unless the edit makes that completion the latest. Active interval tasks offer one-tap “Log done today” on the schedule (today plus the signed-in member), with “Log another date” for the full form, while active next-date tasks offer a primary “Log completion” link to the full form (with optional next date and note) instead of one-tap logging; tasks already done today show Done today with quiet View history and “Log another date”. Task titles open task detail, where Edit task and Archive task (with confirmation) live; quick-log success names the task, and the empty schedule puts Add your first task inside the empty card while hiding the Archived tasks link until an archived task exists. Notes are household-private plain text, autoescaped on task detail with line breaks preserved, and shown only in completion history; they never affect last-done dates, elapsed time, median cadence, suggested dates, next dates, or attribution.
- Review logged completions, explicit scheduled next dates, and suggested dates together on the calendar at `/calendar/`. A compact legend explains the accessible non-color-only entry encoding: Completed entries use a solid mint chip with a check icon, Scheduled entries use a warm amber double left border and wash with a calendar icon, Suggested (estimate) entries use a dashed green outline with a clock icon, archived completed entries use a neutral outside-month chip with an Archived pill inside the bordered entry, and completed entries with a note show a subtle note icon with screen-reader “Has note” text plus a conditional Has note legend item without exposing note text on the calendar; Scheduled is always-visible in the legend. Kind labels such as “Completed: Task”, “Scheduled next date: Task”, and “Suggested estimate: Task” remain available to screen readers, and scheduled entries never show completion-note indicators. Today is marked with a solid green date circle and a Today cue in the agenda. Suggested dates are estimates, not deadlines; recorded next dates are explicit plans. The desktop view uses a month grid and activity agenda; mobile uses the agenda. Archived-task completions remain visible and labeled, including when filtering by task, category, or subcategory; archived next-date tasks show only their completed entries and are excluded from scheduled entries, Upcoming dates, and undated tasks. Archived sidebar tasks and the selected subcategory’s parent category are marked, long filter summaries clamp while remaining fully accessible, and zero-task households see an empty state with Add a task instead of empty filters and without a duplicate header CTA. Find active tasks without a scheduled or suggested date in the filtered undated list, with a Clear filter link when a filter is active, and return to the current month whenever you browse another month. Calendar and task-detail links preserve a safe return path and active mobile filters stay open; filter disclosure uses the same 60em breakpoint as the single-column layout. The next three upcoming dates appear in an always-honest “Upcoming dates” panel above the calendar (active tasks only, respecting active filters, mixing recorded next dates tagged Scheduled and target-interval suggestions tagged Suggested, today inclusive, with the year shown when a date falls outside the current year) and an empty selected month offers a jump link to the month of the next future scheduled or suggested date from any active filtered task.
- Correct completions or undo the most recent correction first; summaries use the current valid completion dates and latest completion’s recorded next date. Corrected completions show an Edited badge with a collapsible correction history (before/after dates, attribution, notes, and next dates, editor, time, and undone state); next-date-only and note-only corrections create history and can be undone to restore all previous fields (date, attribution, note, and next date), while long or multiline note changes show a concise preview plus an expandable full note change and next-date changes render old → new safely with “Not set” for blanks. Legacy revisions with empty before/after next dates show no next-date change line and remain undoable. Saving an unchanged correction (including a note equal after whitespace and line-ending normalization) reports that there are no changes to save.
- Show the last-completed date and elapsed time, the typical gap (median) after at least three dates, and the mode-appropriate next date. Interval tasks calculate an optional target-based suggested date from the target interval added to the last completion (unavailable without either value or when the result exceeds December 31, 9999); next-date tasks show the recorded next date or “No next date set” and never show a suggested date, with task detail offering Update next date/Set next date for the latest completion and history cards distinguishing each “Recorded next date”. Suggested dates are calculated, not stored; next dates are optional completion fields and can be `9999-12-31` safely. Schedule cards sort uncompleted tasks first, then dated tasks (scheduled or suggested) earliest first, then completed tasks without a next date by name. Archived tasks have no active next-date or suggested display on the calendar/detail summary; their recorded completion fields remain in history. The estimate disclaimer appears once above the schedule task list rather than repeating on every card.
- Archive and restore tasks without losing their history. Archiving from task detail asks for confirmation; archived task cards show last-done context and keep a View history link, and their detail page offers Restore task without active next-date or suggested-date summaries or actions; restoring immediately re-surfaces a preserved next date.
- Invite members with private, single-use links that expire after seven days and can be revoked, and the invitation page shows who invited you when available. The new link is shown in a readonly field with a Copy link button and a reminder to copy it before leaving. Invitation lists use semantic status pills (Active, Used, Expired, Revoked) with the matching timestamp (Expires, Used, Expired, or Revoked), creator info, and uniquely labelled revoke buttons. Already-member and expired/revoked/used states have distinct copy, and an authenticated memberless invitation page shows which account is signed in.
- Accounts without a current household membership see a friendly 403 “No household access” page with sign-out, while invitation links remain reachable. Removed members cannot open household pages but can sign out and accept a new invitation.

Reminders, attachments, time-of-day, offline editing, and multiple households per account are outside the MVP.

## Run locally

Requires Python 3.12 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver
```

`requirements.txt` contains runtime dependencies (Django and Gunicorn); `requirements-dev.txt` includes it and adds Playwright for browser tests.

Open `http://127.0.0.1:8000/` and create the first account. The app uses SQLite by default and stores its database in the repository root. For an isolated database, set `DATABASE_PATH` to an absolute path outside the repository.

Set `HOUSEHOLD_TIMEZONE` to any valid IANA time zone (for example, `HOUSEHOLD_TIMEZONE=Asia/Manila`) to choose the local calendar day used for elapsed time, suggested dates, and future-date validation. It defaults to `UTC`; an invalid zone name fails at startup. The host OS must provide IANA timezone data for Python's `zoneinfo` (for example, install the `tzdata` package on minimal Debian/Ubuntu images).

The app serves its service worker at `/service-worker.js` with `/` scope. The worker precaches the context-free public `/offline/` page plus static CSS, JavaScript, and icons using credential-free requests, uses network-first navigation and static asset loading with an offline fallback, and never caches authenticated HTML. The Try again button reloads the requested page (or opens the app home from `/offline/`), announces still-offline feedback when offline, and retries automatically when back online. Offline editing remains out of scope.

## Browser tests

The end-to-end suite uses Chromium through Playwright:

```sh
.venv/bin/playwright install chromium
.venv/bin/python manage.py test households.tests.test_e2e
```

The suite exercises the user-facing PWA with isolated test data, including two-account invitation and shared-history flows, completion notes create/edit/undo and calendar note indicators, explicit next-date scheduling create/log/edit/undo/backdated/archive-restore and scheduled calendar encoding/filters/Upcoming dates, desktop/mobile (390 and 320) and 200% text-resize layouts, quick log retention for interval tasks, next suggested dates and jump-to-month behavior, and service worker metadata.

Non-browser tests cover models, completion notes, explicit next-date scheduling forms/views/revisions/calendar context/CSS/CSP guardrails, calendar entry encoding, review fixes, standalone improvements, slice-2 membership/calendar/audit behavior, and production/backup tooling:

```sh
.venv/bin/python manage.py test households.tests.test_models households.tests.test_review_fixes households.tests.test_improvements households.tests.test_slice2 households.tests.test_production_settings households.tests.test_backup_tools
```

## Production (Host 1) and live-readiness artifacts

HomeCycle's production profile is `homecycle.settings_production` (set `DJANGO_SETTINGS_MODULE=homecycle.settings_production`). It fails closed unless explicit production environment values are supplied: a strong `SECRET_KEY`, explicit `ALLOWED_HOSTS`, explicit HTTPS `CSRF_TRUSTED_ORIGINS` with valid host/port, and an absolute `DATABASE_PATH` outside the repository. `STATIC_ROOT` is configurable (default `/opt/homecycle/staticfiles`) and `LOG_LEVEL` is validated (default `INFO`) with both paths still required to be valid if overridden. HTTPS proxy headers, secure cookies, HSTS, clickjacking/nosniff protections, and invitation-token log redaction are enabled there.

Deployment templates and the full operator runbook live in [deploy/README.md](deploy/README.md): Host 1 topology, permission matrix, Gunicorn + Nginx + journald + systemd app/backup/health timer templates, backup/restore/health drills, smoke checks, rollback, and the operator-only live cutover checklist. The templates are local artifacts only; no live host, DNS, TLS, secrets, or systemd services are provisioned or executed by this repository. Household Assistant integration routes (`R5`) remain unbuilt and the Pantry `R4`/approval gate remains open.

Backups use the SQLite online backup API (read-only source, timeout 20) and an OpenSSL AES-256-CBC PBKDF2/salted V2 envelope with per-backup salt, key material passed via stdin (never argv), and a separate Python-derived HMAC-SHA256 over the envelope header/salt/ciphertext; older manifest versions are rejected. Manifest/prune/restore checks fail closed on unsafe paths, symlinks, and insecure permissions; create/prune and restore serialize through private lock files, prune cleans orphan managed backups safely, and backup/health/restore ownership and error boundaries remain root-sandboxed. Gunicorn production config (`deploy/gunicorn.conf.py`) disables access logs and renders error logs through the same token-redacting formatter.

Run management commands with isolated paths and private backup directories/keys (for example `0700` backup dir, `0400` key file). Production backup/health units are root-sandboxed with only `CAP_DAC_READ_SEARCH` and do not load the app env file; the app user `homecycle` cannot read the root-only key or backups. Restore supports `--owner`/`--group` so production restores preserve `homecycle:homecycle` ownership:

```sh
# Encrypted, verified SQLite online backup + manifest (production: run as root via systemd/sudo env DJANGO_SETTINGS_MODULE=homecycle.settings).
.venv/bin/python manage.py homecycle_backup --database /var/lib/homecycle/homecycle.sqlite3 --backup-dir /var/backups/homecycle --key-file /etc/homecycle/backup.key

# Verify and restore (stop the service first; --force replaces an existing DB/sidecars; --owner/--group set restored DB ownership).
.venv/bin/python manage.py homecycle_restore --backup-file /var/backups/homecycle/<file>.backup --manifest /var/backups/homecycle/<file>.manifest.json --key-file /etc/homecycle/backup.key --database /var/lib/homecycle/homecycle.sqlite3 --owner homecycle --group homecycle --force

# Read-only health check: exit 0 ok, 2 degraded, 1 error; JSON output. Pass --key-file to verify HMAC (production health unit does).
.venv/bin/python manage.py homecycle_health --database /var/lib/homecycle/homecycle.sqlite3 --backup-dir /var/backups/homecycle --key-file /etc/homecycle/backup.key
```
