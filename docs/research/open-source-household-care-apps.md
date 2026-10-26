# Open-source household care and recurring chore apps

Research date: 2026-10-23. Scope: open-source projects that overlap with HomeCycle's confirmed baseline of recurring household-care tasks, manual completion history, optional target intervals, observed-frequency summaries, and one shared household schedule without roles or reminders ([HomeCycle README](../../README.md)).

## Method and selection

I reviewed four projects: **Donetick**, **Grocy**, **Baby Buddy**, and **Loop Habit Tracker**. Each had to overlap on at least two of recurring schedules, completion history, shared household access, care-event logging, or interval/frequency tracking. Generic project/task managers such as Vikunja and Tasks.org were excluded because their household or care semantics are incidental. HomeChart was also excluded: its vendor states that its products are not open source, and the public repository is documentation-only ([Candid Development](https://candid.dev/open-source), [candiddev/homechart](https://github.com/candiddev/homechart)).

Claims below are pinned to repository source or first-party documentation. Release dates come from GitHub releases. I did not deploy or exercise the apps, so statements about absence mean "not found in the documented model or source", not "impossible via an integration".

## Bottom line

- **Donetick is the closest overall match**: shared household groups, recurring chores, a real completion-history table, editable history, and adaptive scheduling from past completions. It is also much broader than HomeCycle: roles, assignments, approvals, points, reminders, attachments, and MFA.
- **Grocy is the closest match for HomeCycle's specific interval idea**: chores have a target period and a displayed "average execution frequency" computed from completion logs. That is almost exactly "target interval plus observed frequency", but as one module inside a household ERP.
- **Baby Buddy is the closest care-domain sibling**: timestamped feeding/sleep/diaper/medication events, multiple caregivers, editable times, and interval reports. It does not model general recurring chores, though medication entries carry a next-dose interval.
- **Loop Habit Tracker is the best reference for frequency representation and history editing**, but it is single-user and local-only.
- None of the four combines a PWA, one shared household schedule, optional attribution, and a deliberately small non-gamified scope. That gap is HomeCycle's opportunity, provided it does not copy the surrounding machinery.

## Feature comparison

| Project | Recurring schedule / target interval | Completion history and corrections | Observed-frequency summary | Shared household | Attribution | Reminders |
|---|---|---|---|---|---|---|
| **HomeCycle** (baseline) | Recurring tasks; optional target interval | Manual completion events; backdate and correct | Planned | One shared schedule; no roles | Optional | None initially |
| **Donetick** (AGPL-3.0) | Daily, weekly, monthly, yearly, N-unit intervals, day-of-week/month, adaptive | `ChoreHistory`; edit performed date/due date/notes; delete with permission | Adaptive scheduler derives next due from historical gaps; no documented target-vs-observed card | Circles/groups; admin and manager roles | Recorded; `completedBy` is non-null | Push, Telegram, Discord, Pushover |
| **Grocy** (MIT) | Hourly, daily, weekly, monthly, yearly, manual, adaptive; period interval | `chores_log`; skipped and undone flags; undo then re-log | Average execution frequency displayed; mean only, no sample size | Multi-user; assignments and rotation | Recorded as `done_by_user_id` | No built-in reminder delivery documented |
| **Baby Buddy** (BSD-2-Clause) | Medication-only next-dose interval; no general recurring schedule; timers | Timestamped care events; editable times; delete | Interval reports for feeding, diaper changes, medication | Multiple caregivers with role permissions | Partial: timer owner only; most event models lack a user field | Timers, not scheduled reminders |
| **Loop Habit Tracker** (GPL-3.0) | Daily, N times per week/month, every-N-days style frequencies | Per-date checkmark/value; any past date editable | Frequency charts and habit score | No; single-user local Android app | None | Per-habit reminders |

## 1. Donetick

**What it is.** A self-hostable Go/React task and chore manager. The README describes family/group sharing and an unusually broad recurrence engine: daily, weekly, monthly, yearly, specific months and weekdays, arbitrary intervals, and "adaptive" scheduling that "learns from historical completions to suggest due dates" ([README](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/README.md)). It offers a single-circle deployment mode that hides group management and adds new OIDC users to one shared household circle, which is closer to HomeCycle's single-schedule assumption ([README, single-circle mode](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/README.md#L214-L224)).

**Relevant mechanics.**

- A chore belongs to a circle, can be assigned to one or many users, and has an assignment strategy such as random, round-robin, or least-completed ([chore model](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/internal/chore/model/model.go#L30-L80)).
- `ChoreHistory` stores `performed_at`, `completed_by`, `assigned_to`, `due_date`, `notes`, and a status covering completed, skipped, missed, rejected, and rescheduled ([chore model](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/internal/chore/model/model.go#L99-L130)).
- A dedicated `PUT /chores/{id}/history/{history_id}` endpoint can change `performedAt`, `dueDate`, and notes. The handler allows the completer, the assignee, or a circle admin/manager; other members are rejected ([history handler](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/internal/chore/handler.go#L2725-L2830)). Deletion has its own ownership/role check ([chore model](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/internal/chore/model/model.go#L216-L239)).
- Adaptive scheduling is real in the current source: it takes chore history, computes a weighted mean of gaps with a 0.5 decay factor, and schedules the next due date from that mean ([scheduler](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/internal/chore/scheduler.go#L382-L425)). This is an observed-frequency calculation, but it is used to drive scheduling rather than shown as a target-vs-observed summary.
- Due-date-based and completion-date-based recurrence are an explicit user choice ([README](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/README.md#L31-L32)).

**Gaps relative to HomeCycle.** Donetick records who completed every chore; attribution is not optional. Its correction rules are permission-based, whereas HomeCycle wants any household member to manage shared history without roles. It is active but pre-1.0 (`v0.1.83`, released 2026-10-18; source last changed 2026-10-23), AGPL-3.0, and carries a large surface area: approvals, points, completion windows, NFC, attachments, time tracking, MFA, webhooks, and multiple notification channels.

**Lesson.** Borrow the separation between a task definition and an append-oriented history of what happened. Borrow the explicit choice between due-date-based and completion-based recurrence. Do not borrow the role model, assignment rotation, gamification, or approval workflow.

## 2. Grocy

**What it is.** A mature self-hosted PHP household-management application ("ERP beyond your fridge") whose Chores module sits alongside stock, recipes, meal planning, shopping, batteries, and equipment ([README](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/README.md)). The README documents an installable PWA without offline capability, multi-user login, and a REST API. Active: `v4.7.1` released 2026-09-04; source last changed 2026-09-16. License: MIT.

**Relevant mechanics.**

- Chores have period types `hourly`, `daily`, `weekly`, `monthly`, `yearly`, `manually`, and `adaptive`, plus a period interval and configuration for weekdays/months ([ChoresService constants](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/services/ChoresService.php#L7-L17)). The chore form exposes period type, interval, start date, date-only tracking, rollover, and assignment type ([chore form](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/views/choreform.blade.php#L69-L260)).
- Tracking writes a `chores_log` row with an arbitrary `tracked_time` and `done_by_user_id`; date-only chores normalize the time to midnight ([TrackChore](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/services/ChoresService.php#L163-L224)). Skipped executions are logged, and undo marks a row `undone` rather than deleting it ([UndoChoreExecution](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/services/ChoresService.php#L226-L245)).
- The database computes observed frequency directly: `chores_execution_timeline` calculates hours between consecutive non-undone completions, and `chores_execution_average_frequency` averages them ([migration 0167](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/migrations/0167.sql#L7-L25)). The chore card displays "Average execution frequency" in humanized days ([chore card](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/public/viewjs/components/chorecard.js#L34-L41)).
- Adaptive chores use that average to estimate the next execution time ([migration 0167](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/migrations/0167.sql#L86-L86)).

**Gaps and cautions.** The average is a single mean with no sample count or dispersion, so a few long gaps can dominate it. More importantly, the frequency view filters `undone` but not `skipped`, while the chore-details query excludes skipped entries for last-done and completion count ([ChoresService](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/services/ChoresService.php#L110-L140)). That inconsistency is a useful warning: HomeCycle must define exactly which records count as "completed" before computing any frequency. Grocy is also an ERP, not a focused care app; its chores module inherits assignments, product consumption, and a large administrative surface. No built-in reminder delivery is documented.

**Lesson.** Grocy shows that target period and observed frequency can coexist cleanly. HomeCycle should copy the conceptual separation and the date-only flag, but not the mean-only statistic or the ERP breadth.

## 3. Baby Buddy

**What it is.** A Django web app for caregivers to log baby care: sleep, feedings, diaper changes, tummy time, medication, temperature, growth measurements, and notes, with a dashboard, timeline, and reports ([README](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/README.md)). It supports multiple children and multiple user accounts. Active: `v2.11.0` released 2026-09-19; source last changed 2026-10-12. License: BSD-2-Clause.

**Relevant mechanics.**

- The core model is a set of timestamped event types rather than reusable scheduled tasks. `Feeding` has child, start, end, duration, type, method, amount, notes, and tags; `DiaperChange` has child, time, wet/solid, color, amount, notes, and tags ([models](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/core/models.py#L269-L390)). The entry documentation explicitly says the user can modify the child or time/date before submitting ([adding entries](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/docs/user-guide/adding-entries.md)).
- Timers can be edited, restarted, deleted, or converted into a feeding/sleep/tummy-time entry; a timer belongs to a user ([timer model](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/core/models.py#L643-L690), [timer docs](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/docs/user-guide/using-timers.md)).
- Reports include feeding intervals, diaper-change intervals, medication frequency, and medication intervals, alongside amounts, durations, sleep patterns, and growth charts ([reports/views.py](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/reports/views.py#L106-L125), [medication reports](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/reports/views.py#L464-L500)). This is observed-interval reporting, not target-versus-observed comparison.
- Medication entries can carry a `next_dose_interval`; the model derives `next_dose_time` and `next_dose_ready`, so an individual medication log can express a target interval ([medication model](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/core/models.py#L800-L875)). This is event-level, not a general task-level recurrence rule.
- A caregiver is a Django group with model permissions: by default it can view children and most event types, add/edit entries, and cannot delete entries or manage users/settings ([managing users](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/docs/user-guide/managing-users.md)). The role is instance-wide, not per child.

**Gaps and cautions.** Apart from medication's next-dose interval, there is no general recurring task, target interval, or shared "schedule" in the HomeCycle sense. Attribution is partial: `Feeding` and `DiaperChange` have no user foreign key; only `Timer` records its owner, so the data does not reliably answer "who logged this feeding?" in the general case. The schema is child- and care-type-specific, which would be over-fitting for HomeCycle's generic household tasks.

**Lesson.** Baby Buddy demonstrates low-friction event capture, editable timestamps, and interval reports as a first-class view. HomeCycle can keep the generic task/completion shape and still offer care-appropriate interval summaries; it does not need separate tables per care type.

## 4. Loop Habit Tracker

**What it is.** A local-only Android habit tracker with checkmarks, flexible schedules, charts, widgets, and reminders ([README](https://github.com/iSoron/uhabits/blob/82c1ff287a8ac05321bfa95b61399fa8a2d1da5b/README.md)). It is the smallest and most focused project in this set. Active: `v2.3.2` released 2026-10-17; source last changed 2026-10-22. License: GPL-3.0.

**Relevant mechanics.**

- A habit's target frequency is stored as a rational `numerator/denominator`: daily is `1/1`, three times per week is `3/7`, and arbitrary denominators support schedules such as every other day ([Frequency.kt](https://github.com/iSoron/uhabits/blob/82c1ff287a8ac05321bfa95b61399fa8a2d1da5b/uhabits-core/src/commonMain/kotlin/org/isoron/uhabits/core/models/Frequency.kt#L21-L44)). The UI strings expose "N times per week/month" ([strings.xml](https://github.com/iSoron/uhabits/blob/82c1ff287a8ac05321bfa95b61399fa8a2d1da5b/uhabits-android/src/main/res/values/strings.xml#L214-L215)).
- The history card lets the user tap any date, including past dates, and create or update the checkmark for that date ([HistoryCard.kt](https://github.com/iSoron/uhabits/blob/82c1ff287a8ac05321bfa95b61399fa8a2d1da5b/uhabits-core/src/commonMain/kotlin/org/isoron/uhabits/core/ui/screens/habits/show/views/HistoryCard.kt#L79-L140)). This is a per-date value model rather than an append-only event log.
- The frequency card computes observed weekday frequency from the original entries, while the habit score and charts summarize consistency over time ([FrequencyCard.kt](https://github.com/iSoron/uhabits/blob/82c1ff287a8ac05321bfa95b61399fa8a2d1da5b/uhabits-core/src/commonMain/kotlin/org/isoron/uhabits/core/ui/screens/habits/show/views/FrequencyCard.kt#L35-L50)).
- Data stays on-device; there is no account or sharing. Export is CSV or SQLite. Reminders are per habit.

**Gaps.** No shared household, no members, no attribution, no care-specific task metadata, and no server/sync. The habit-score and streak framing can also create guilt, which is a poor fit for care work.

**Lesson.** Loop is the clearest example of separating a target frequency from observed frequency and of making past-date correction trivial. HomeCycle can reuse those interaction ideas without adopting streaks, scores, or gamification.

## Cross-project findings

### 1. Recurrence has two clocks

Donetick makes the choice explicit: recur from the previous due date, or from the actual completion date ([README](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/README.md#L31-L32)). Grocy has the same tension through rollover, adaptive periods, and last-tracked-based next estimates. Loop treats frequency as a target rate independent of a calendar due date.

HomeCycle's baseline (manual history, optional interval, no reminders) fits a **care cadence**, not a hard deadline. The simplest coherent rule is: the target interval describes the intended rhythm, and the next suggested date is the last completion plus that interval, clearly labeled as an estimate. If a fixed calendar cadence is ever needed, it should be a separate, explicit mode rather than an implicit behavior.

### 2. History is the source of truth

All four projects store more than a single `last_completed_at` value. Donetick has a history table; Grocy has a log with per-event metadata; Baby Buddy has per-event timestamps and reports; Loop has per-date entries and charts. HomeCycle should do the same: every completion is a row, and "last done", "observed frequency", and "next suggested" are derived views.

### 3. Corrections need an explicit policy

The projects show three patterns:

- **Soft-delete/undo** (Grocy): the original row remains, marked `undone` with a timestamp.
- **Mutable history** (Donetick): the performed date, due date, and notes can be edited, with ownership/role checks.
- **Editable per-date value** (Loop, Baby Buddy): the entry is simply changed.

HomeCycle's "any member can backdate and correct" rule is simpler than all three. A good fit is an append-only completion record with an optional `voided_at` (and perhaps `correction_of`), so statistics can exclude mistakes while the original entry remains auditable. If that is too much for the first release, at minimum soft-delete rather than hard-delete. Either way, corrections must be reflected in observed-frequency calculations.

### 4. Frequency summaries need guardrails

Grocy's average is `AVG(frequency_hours)` over intervals between non-undone completions, with no sample size or dispersion and with skipped entries still eligible ([migration 0167](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/migrations/0167.sql#L7-L25)). Donetick's adaptive schedule uses a recency-weighted mean of gaps, which is reasonable for scheduling but opaque as a user-facing statistic ([scheduler](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/internal/chore/scheduler.go#L382-L425)). Baby Buddy reports intervals graphically; Loop charts frequency and computes a score.

For HomeCycle, the useful summary is not a single magic number. Show:

- number of completions and the date range covered;
- last completion;
- median interval (robust to outliers) and, if useful, mean;
- target interval alongside observed interval, with the difference in days;
- "not enough history" until there are at least two or three completions.

Exclude voided and duplicate same-day records according to a documented rule. For date-only care tasks, compute in whole days; for timestamped tasks, compute in hours/days. Do not silently treat a date-only completion as midnight and then report fractional days.

### 5. Flat access does not mean no identity

Donetick has circle roles, assignments, private chores, approvals, and permission-checked history edits. Baby Buddy has an instance-wide caregiver role with additive Django permissions. Grocy has multi-user assignment and rotation. HomeCycle explicitly wants none of that: one shared schedule, any member can manage tasks and history, attribution optional.

That is a real simplification, but it requires separating two concepts that the other projects conflate:

- **Access identity**: who can reach the household's data.
- **Attribution label**: which member, if any, is associated with a completion.

A nullable `completed_by_member_id` (or a free-text "someone" option) satisfies the second without forcing every household member to have an account or a role. Authorization can be "is a member of this household" with no role column. Destructive actions should be recoverable through undo/void rather than gated by roles.

### 6. Scope creep is the default

Every project accumulated adjacent features: Grocy has stock, recipes, meal plans, batteries, and shopping; Donetick has points, rewards, approvals, NFC, attachments, time tracking, MFA, and notification channels; Baby Buddy has growth percentiles and medical-style reports; Loop has widgets, Tasker integration, and habit scoring. These are coherent for their products, but none is implied by HomeCycle's baseline.

The confirmed HomeCycle scope is deliberately smaller: recurring tasks, manual completion history, optional interval, observed summary, one shared schedule, no roles, no reminders, optional attribution, no calendar-photo import. The research supports keeping it that way.

### 7. No reviewed project documents calendar-photo import

Capture in these projects is manual, timer-based, or API-driven. Grocy's camera use is barcode scanning for products, not calendar OCR; Donetick supports photo attachments and NFC, not import. HomeCycle's manual-first workflow is consistent with the state of the art here, and calendar-photo import remains a genuine differentiator rather than a catch-up feature.

## Recommendation for HomeCycle

1. **Keep the domain model small.** A household, members (with optional auth identity), tasks (`name`, optional `target_interval_days`, archived flag), and completions (`completed_on` date, optional local time, nullable member, note, `voided_at`). Derive aggregates; do not store a `last_completed_at` or `average_frequency` column that can drift from history.
2. **Make the target interval a rhythm, not a deadline.** Use last completion plus target interval for a suggested next date, and label it as an estimate. Do not generate overdue states or guilt-inducing streaks in the first release.
3. **Show target and observed side by side, with uncertainty.** Report sample size, median, mean, last done, and the delta from target. Treat fewer than three completions as insufficient data. Exclude voided and duplicate same-day records explicitly. This is where HomeCycle can improve on Grocy's mean-only display.
4. **Treat corrections as normal household behavior.** Any member can backdate, edit, or void a completion. Prefer an append-only record with a void marker over silent mutation, and always recompute statistics from the corrected set.
5. **Keep access flat and attribution nullable.** One household membership check, no role column, no per-task ownership or privacy. Do not require a member to be selected for a completion. This is simpler than Donetick, Grocy, or Baby Buddy and matches the product decision.
6. **Do not build reminders, assignments, rotation, points, approvals, or notification integrations now.** The comparison shows these are separable add-ons, not prerequisites for history or frequency. Keep timestamps and member references clean so they can be added later if the product decides to.
7. **Stay generic rather than care-type-specific.** Baby Buddy's per-event tables are appropriate for baby care but would fragment HomeCycle's task model. A single task/completion model can still answer "When did Maki last have a bath?" and can support any household-care task.
8. **Use the PWA angle deliberately.** Among this set, the shared-household apps are self-hosted server applications, while the offline-first app is single-user. A shared-household PWA is a credible gap; if HomeCycle adds offline support, synchronization is the hard part, so do not let the sync design expand the first-release feature set.

## Confidence and limits

- Source claims were checked against the repositories at the commits linked above; release and activity dates were checked through GitHub releases and repository metadata on 2026-10-23.
- I did not run the applications, so UI behavior beyond the documented/source-level behavior is not verified. "No" or "not documented" means not found in the README, docs, models, or relevant source, not proof that a plugin or fork cannot provide it.
- License statements are as declared by each repository: Donetick AGPL-3.0, Grocy MIT, Baby Buddy BSD-2-Clause, Loop GPL-3.0. AGPL/GPL are copyleft; if HomeCycle ever reuses code rather than reimplementing ideas, license compatibility needs a separate review.
- Star counts and popularity are deliberately not used as evidence of quality or completeness.

## Sources

- Donetick: [repository](https://github.com/donetick/donetick), [README](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/README.md), [chore model](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/internal/chore/model/model.go), [history handler](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/internal/chore/handler.go), [adaptive scheduler](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/internal/chore/scheduler.go), [license](https://github.com/donetick/donetick/blob/663e7fdf44a2ac949edb133858fe86efd10aa706/LICENSE.md), [v0.1.83 release](https://github.com/donetick/donetick/releases/tag/v0.1.83).
- Grocy: [repository](https://github.com/grocy/grocy), [README](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/README.md), [chore service](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/services/ChoresService.php), [frequency migration](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/migrations/0167.sql), [chore card](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/public/viewjs/components/chorecard.js), [license](https://github.com/grocy/grocy/blob/41206cb90154e0d17d3e108cc1f182b94fdb465d/LICENSE.md), [v4.7.1 release](https://github.com/grocy/grocy/releases/tag/v4.7.1).
- Baby Buddy: [repository](https://github.com/babybuddy/babybuddy), [README](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/README.md), [models](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/core/models.py), [reports](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/reports/views.py), [managing users](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/docs/user-guide/managing-users.md), [adding entries](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/docs/user-guide/adding-entries.md), [license](https://github.com/babybuddy/babybuddy/blob/09629cf633cf3a2059a21ade4cea7ea4d846422f/LICENSE), [v2.11.0 release](https://github.com/babybuddy/babybuddy/releases/tag/v2.11.0).
- Loop Habit Tracker: [repository](https://github.com/iSoron/uhabits), [README](https://github.com/iSoron/uhabits/blob/82c1ff287a8ac05321bfa95b61399fa8a2d1da5b/README.md), [frequency model](https://github.com/iSoron/uhabits/blob/82c1ff287a8ac05321bfa95b61399fa8a2d1da5b/uhabits-core/src/commonMain/kotlin/org/isoron/uhabits/core/models/Frequency.kt), [history card](https://github.com/iSoron/uhabits/blob/82c1ff287a8ac05321bfa95b61399fa8a2d1da5b/uhabits-core/src/commonMain/kotlin/org/isoron/uhabits/core/ui/screens/habits/show/views/HistoryCard.kt), [license](https://github.com/iSoron/uhabits/blob/82c1ff287a8ac05321bfa95b61399fa8a2d1da5b/LICENSE.txt), [v2.3.2 release](https://github.com/iSoron/uhabits/releases/tag/v2.3.2).
- Excluded project: [HomeChart repository](https://github.com/candiddev/homechart), [Candid Development open-source statement](https://candid.dev/open-source).
