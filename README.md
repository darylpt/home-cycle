# HomeCycle

HomeCycle is a shared household progressive web app for tracking recurring care routines and when they were last completed.

## MVP behavior

- Create one household with individual accounts and equal member permissions.
- Track recurring tasks with a name and an optional positive whole-day target interval.
- Record one date-only completion per task per calendar day, with optional member attribution.
- Correct or undo completion changes; summaries use the current valid completion dates.
- Show the median gap after at least three dates, the last completed date, and an optional target-based suggested date. Suggestions are estimates, not deadlines.
- Archive and restore tasks without losing their history.
- Invite members with private, single-use links that expire after seven days and can be revoked.

Reminders, calendar views, attachments, time-of-day, offline editing, and multiple households per account are outside the MVP.

## Run locally

Requires Python 3.12 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver
```

Open `http://127.0.0.1:8000/` and create the first account. The app uses SQLite by default and stores its database in the repository root.

## Browser tests

The end-to-end suite uses Chromium through Playwright:

```sh
.venv/bin/playwright install chromium
.venv/bin/python manage.py test households.tests.test_e2e
```

The suite exercises the user-facing PWA with isolated test data, including two-account invitation and shared-history flows.