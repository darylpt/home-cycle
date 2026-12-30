# HomeCycle

HomeCycle is a shared-household progressive web app for seeing how long it has been since a care task was last done, and who optionally logged it.

## MVP behavior

- Create one household with individual accounts and equal member permissions.
- Set a recurring task with an optional positive whole-day target interval; see elapsed time since the last completion.
- Classify a task with an optional household category and subcategory by typing a label or reusing one. Existing and unclassified tasks keep working.
- Record one date-only completion per task per calendar day, with optional member attribution. Active tasks offer one-tap “Log done today” on the schedule (today plus the signed-in member), with “Another date” for the full form; tasks already done today show View history and “Log earlier date”.
- Review logged completions and suggested dates together on the calendar at `/calendar/`. Each date is labeled Completed or Suggested; suggested dates are estimates, not deadlines. The desktop view uses a month grid and activity agenda; mobile uses the agenda. Archived-task completions remain visible and labeled, including when filtering by task, category, or subcategory. Find active tasks without a suggested date in the filtered undated list, with a Clear filter link when a filter is active. Calendar and task-detail links preserve a safe return path and active mobile filters stay open.
- Correct completions or undo the most recent correction first; summaries use the current valid completion dates. Corrected completions show an Edited badge with a collapsible correction history (before/after dates and attribution, editor, time, and undone state); saving an unchanged correction reports that there are no changes to save.
- Show the last-completed date and elapsed time, the typical gap (median) after at least three dates, and an optional target-based suggested date. The suggestion adds the target interval to the last completion date; it is unavailable without either value or when the result exceeds December 31, 9999. Suggested dates are calculated, not stored; archived tasks have no suggestions on the calendar.
- Archive and restore tasks without losing their history. Archiving asks for confirmation; archived tasks keep a View history link, and their detail page offers Restore task without suggested dates.
- Invite members with private, single-use links that expire after seven days and can be revoked, and the invitation page shows who invited you when available. The new link is shown in a readonly field with a Copy link button and a reminder to copy it before leaving. Already-member and expired/revoked/used states have distinct copy.
- Accounts without a current household membership see a friendly 403 “No household access” page with sign-out, while invitation links remain reachable. Removed members cannot open household pages but can sign out and accept a new invitation.

Reminders, attachments, time-of-day, offline editing, and multiple households per account are outside the MVP.

## Run locally

Requires Python 3.12 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver
```

Open `http://127.0.0.1:8000/` and create the first account. The app uses SQLite by default and stores its database in the repository root.

Set `HOUSEHOLD_TIMEZONE` to any valid IANA time zone (for example, `HOUSEHOLD_TIMEZONE=Asia/Manila`) to choose the local calendar day used for elapsed time, suggested dates, and future-date validation. It defaults to `UTC`; an invalid zone name fails at startup.

The app serves its service worker at `/service-worker.js` with `/` scope. The worker precaches the context-free public `/offline/` page plus static CSS, JavaScript, and icons using credential-free requests, uses network-first navigation and static asset loading with an offline fallback (including a Try again button that opens the app home and automatic reload when back online), and never caches authenticated HTML. Offline editing remains out of scope.

## Browser tests

The end-to-end suite uses Chromium through Playwright:

```sh
.venv/bin/playwright install chromium
.venv/bin/python manage.py test households.tests.test_e2e
```

The suite exercises the user-facing PWA with isolated test data, including two-account invitation and shared-history flows, calendar tablet/mobile layouts, and service worker metadata.

Non-browser tests cover models, review fixes, and standalone improvements:

```sh
.venv/bin/python manage.py test households.tests.test_models households.tests.test_review_fixes households.tests.test_improvements households.tests.test_slice2
```
