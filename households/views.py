import calendar as month_calendar
import hashlib
import secrets
import time
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import F
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateformat import format as format_date
from django.utils.http import url_has_allowed_host_and_scheme
from django.template.loader import render_to_string
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forms import CompletionForm, SignUpForm, TaskForm
from .models import (
    Completion,
    CompletionRevision,
    Household,
    Invitation,
    Membership,
    Task,
    compute_suggested_date,
    format_day_count,
    format_target_rhythm,
    normalize_completion_note,
)


SQLITE_LOCK_RETRIES = 8
SQLITE_LOCK_RETRY_DELAY = 0.05
RHYTHM_WINDOW_MAX = 8


class LastMemberRemovalError(Exception):
    pass


def household_for_user(user):
    return get_object_or_404(Household, members__user=user)


def is_sqlite_lock_error(exc):
    return "locked" in str(exc).lower()


def run_with_sqlite_retry(operation):
    for attempt in range(SQLITE_LOCK_RETRIES):
        try:
            return operation()
        except OperationalError as exc:
            if not is_sqlite_lock_error(exc) or attempt == SQLITE_LOCK_RETRIES - 1:
                raise
            time.sleep(SQLITE_LOCK_RETRY_DELAY * (attempt + 1))


def safe_next_url(request):
    candidate = request.POST.get("next") or request.GET.get("next")
    if not candidate:
        return None
    if candidate != candidate.strip():
        return None
    if not candidate.startswith("/") or candidate.startswith("//"):
        return None
    if "\\" in candidate:
        return None
    if url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return None


def redirect_with_safe_next(next_url, fallback_view, **kwargs):
    if next_url:
        return HttpResponseRedirect(next_url)
    return redirect(fallback_view, **kwargs)


def format_relative_days(days):
    if days is None or days < 0:
        return ""
    if days == 0:
        return "Today"
    if days == 1:
        return "1 day ago"
    return f"{days} days ago"


def format_gap_days(days):
    if days == 0:
        return "Same day"
    if days == 1:
        return "1 day"
    return f"{days} days"


def format_schedule_overview(done_count, remaining_count):
    if done_count == 0 and remaining_count == 0:
        return ""
    if done_count == 0:
        return f"{remaining_count} {'task' if remaining_count == 1 else 'tasks'} up next"
    if remaining_count == 0:
        return "1 task done today" if done_count == 1 else f"All {done_count} done today"
    return f"{done_count} done today · {remaining_count} up next"


def format_target_comparison(gap_days, target_interval_days):
    if gap_days is None or not target_interval_days:
        return ""
    diff = gap_days - target_interval_days
    if diff == 0:
        return "Matches target"
    if diff < 0:
        delta = abs(diff)
        return f"{delta} day{'s' if delta != 1 else ''} shorter than target"
    return f"{diff} day{'s' if diff != 1 else ''} longer than target"


def format_day_list(gap_values):
    items = [str(value) for value in gap_values]
    if not items:
        return ""
    if len(items) == 1:
        return f"{items[0]} day" if items[0] == "1" else f"{items[0]} days"
    if len(items) == 2:
        return f"{items[0]} and {items[1]} days"
    return f"{', '.join(items[:-1])}, and {items[-1]} days"


def add_task_summary(task, completions, today=None):
    today = today or timezone.localdate()
    records = list(completions)
    if records and hasattr(records[0], "completed_on"):
        ordered = sorted(
            records,
            key=lambda completion: (completion.completed_on, completion.pk or 0),
        )
        dates = [completion.completed_on for completion in ordered]
        latest_completion = ordered[-1]
    else:
        dates = sorted(records)
        latest_completion = None

    task.completion_date_count = len(dates)
    task.last_completed_on = dates[-1] if dates else None
    task.latest_completion = latest_completion
    task.days_since_last_completed = (
        (today - task.last_completed_on).days
        if task.last_completed_on
        else None
    )
    task.observed_median_days = (
        median((later - earlier).days for earlier, later in zip(dates, dates[1:]))
        if len(dates) >= 3
        else None
    )
    task.observed_median_display = (
        format_day_count(task.observed_median_days)
        if task.observed_median_days is not None
        else ""
    )
    fixed_interval_days = (
        task.fixed_target_interval_days
        if task.has_target_rhythm
        else None
    )
    task.target_interval_display = (
        format_day_count(fixed_interval_days) if fixed_interval_days else ""
    )
    task.target_rhythm_label = format_target_rhythm(task)
    if task.uses_next_date_scheduling:
        task.suggested_date = None
        task.scheduled_next_date = (
            latest_completion.next_date if latest_completion is not None else None
        )
        task.upcoming_date = task.scheduled_next_date
        task.upcoming_date_kind = (
            "scheduled" if task.scheduled_next_date is not None else None
        )
    else:
        task.scheduled_next_date = None
        task.suggested_date = compute_suggested_date(
            task, task.last_completed_on
        )
        task.upcoming_date = task.suggested_date
        task.upcoming_date_kind = (
            "suggested" if task.suggested_date is not None else None
        )
    return task


def build_rhythm_strip(task, completions):
    if task.completion_date_count < 3:
        return None
    ordered = sorted(
        list(completions),
        key=lambda completion: (completion.completed_on, completion.pk or 0),
    )
    total_count = len(ordered)
    window = ordered[-RHYTHM_WINDOW_MAX:]
    window_count = len(window)
    is_capped = total_count > RHYTHM_WINDOW_MAX
    has_target = bool(task.has_target_rhythm)
    target_rhythm_label = format_target_rhythm(task) if has_target else ""
    target_interval_days = (
        task.fixed_target_interval_days if has_target else None
    )
    has_fixed_interval_comparison = bool(target_interval_days)
    median_display = format_day_count(task.observed_median_days)
    include_upcoming = task.archived_at is None and task.upcoming_date is not None
    all_dates = [completion.completed_on for completion in window]
    if include_upcoming:
        all_dates.append(task.upcoming_date)
    spans_multiple_years = len({value.year for value in all_dates}) > 1

    nodes = []
    previous_recorded_date = None
    previous_year = None
    for index, completion in enumerate(window):
        current_date = completion.completed_on
        include_year = spans_multiple_years and (
            index == 0 or current_date.year != previous_year
        )
        date_short = format_date(current_date, "M j")
        if include_year:
            date_short = f"{date_short}, {current_date.year}"
        if index == 0:
            gap_days = None
            gap_short = ""
            gap_text = "First in window" if is_capped else "First recorded"
            connector_kind = ""
            target_comparison = ""
        else:
            gap_days = (current_date - previous_recorded_date).days
            gap_short = f"{gap_days}d"
            gap_text = format_gap_days(gap_days)
            connector_kind = "recorded"
            target_comparison = (
                format_target_comparison(gap_days, target_interval_days)
                if has_fixed_interval_comparison
                else ""
            )
        nodes.append(
            {
                "kind": "recorded",
                "date": current_date,
                "iso_date": current_date.isoformat(),
                "date_short": date_short,
                "date_full": format_date(current_date, "M j, Y"),
                "status_label": "Recorded",
                "sr_prefix": "Recorded completion on ",
                "sub_label": "",
                "gap_days": gap_days,
                "gap_short": gap_short,
                "gap_text": gap_text,
                "connector_kind": connector_kind,
                "target_comparison": target_comparison,
            }
        )
        previous_recorded_date = current_date
        previous_year = current_date.year

    has_suggested_node = (
        include_upcoming and task.upcoming_date_kind == "suggested"
    )
    has_scheduled_node = (
        include_upcoming and task.upcoming_date_kind == "scheduled"
    )
    if include_upcoming:
        upcoming_date = task.upcoming_date
        index = len(nodes)
        include_year = spans_multiple_years and (
            index == 0 or upcoming_date.year != previous_year
        )
        date_short = format_date(upcoming_date, "M j")
        if include_year:
            date_short = f"{date_short}, {upcoming_date.year}"
        gap_days = (upcoming_date - previous_recorded_date).days
        if has_scheduled_node:
            kind = "scheduled"
            status_label = "Scheduled next date"
            sr_prefix = "Scheduled next date on "
            sub_label = "Next date"
            connector_kind = "scheduled"
        else:
            kind = "suggested"
            status_label = "Suggested (estimate)"
            sr_prefix = "Suggested next date (estimate) on "
            sub_label = "Suggested"
            connector_kind = "suggested"
        nodes.append(
            {
                "kind": kind,
                "date": upcoming_date,
                "iso_date": upcoming_date.isoformat(),
                "date_short": date_short,
                "date_full": format_date(upcoming_date, "M j, Y"),
                "status_label": status_label,
                "sr_prefix": sr_prefix,
                "sub_label": sub_label,
                "gap_days": gap_days,
                "gap_short": f"{gap_days}d",
                "gap_text": format_gap_days(gap_days),
                "connector_kind": connector_kind,
                "target_comparison": (
                    format_target_comparison(gap_days, target_interval_days)
                    if has_fixed_interval_comparison
                    else ""
                ),
            }
        )

    first_full = format_date(window[0].completed_on, "M j, Y")
    last_full = format_date(window[-1].completed_on, "M j, Y")
    if is_capped:
        accessible_summary = (
            f"Showing the {window_count} most recent of {total_count} "
            f"recorded completions ({first_full} to {last_full})."
        )
    else:
        accessible_summary = (
            f"{total_count} recorded completions from {first_full} to "
            f"{last_full}."
        )
    window_gaps = [
        (later.completed_on - earlier.completed_on).days
        for earlier, later in zip(window, window[1:])
    ]
    gap_heading = "Recent gaps" if is_capped else "Gaps between completions"
    if has_target:
        target_clause = f"; target: {target_rhythm_label}"
    else:
        target_clause = ""
    accessible_summary += (
        f" {gap_heading}: {format_day_list(window_gaps)} "
        f"(median {median_display}{target_clause})."
    )
    if include_upcoming:
        next_full = format_date(task.upcoming_date, "M j, Y")
        if has_scheduled_node:
            accessible_summary += f" Scheduled next date: {next_full}."
        elif has_suggested_node:
            accessible_summary += (
                f" Suggested next date: {next_full} (estimate)."
            )

    for index, node in enumerate(nodes):
        node["outgoing_connector_kind"] = (
            nodes[index + 1]["connector_kind"]
            if index + 1 < len(nodes)
            else ""
        )

    return {
        "total_count": total_count,
        "window_count": window_count,
        "is_capped": is_capped,
        "has_target": has_target,
        "target_rhythm_label": target_rhythm_label,
        "has_fixed_interval_comparison": has_fixed_interval_comparison,
        "target_interval_days": target_interval_days,
        "target_interval_display": (
            format_day_count(target_interval_days)
            if has_fixed_interval_comparison
            else ""
        ),
        "median_display": median_display,
        "nodes": nodes,
        "has_suggested_node": has_suggested_node,
        "has_scheduled_node": has_scheduled_node,
        "accessible_summary": accessible_summary,
    }


def invitation_is_usable(invitation, now=None):
    now = now or timezone.now()
    return (
        invitation.revoked_at is None
        and invitation.consumed_at is None
        and invitation.expires_at > now
    )


def household_members_context(household, invitation_url=None):
    now = timezone.now()
    invitations = list(household.invitations.select_related("created_by"))
    for invitation in invitations:
        if invitation.revoked_at:
            invitation.status = "Revoked"
            invitation.status_key = "revoked"
            invitation.status_date_label = "Revoked"
            invitation.status_date = invitation.revoked_at
        elif invitation.consumed_at:
            invitation.status = "Used"
            invitation.status_key = "used"
            invitation.status_date_label = "Used"
            invitation.status_date = invitation.consumed_at
        elif invitation.expires_at <= now:
            invitation.status = "Expired"
            invitation.status_key = "expired"
            invitation.status_date_label = "Expired"
            invitation.status_date = invitation.expires_at
        else:
            invitation.status = "Active"
            invitation.status_key = "active"
            invitation.status_date_label = "Expires"
            invitation.status_date = invitation.expires_at
        invitation.can_revoke = invitation.status_key == "active"
    members = list(household.members.select_related("user"))
    return {
        "household": household,
        "members": members,
        "invitations": invitations,
        "invitation_url": invitation_url,
        "active_invitation_count": sum(
            1 for invitation in invitations if invitation.can_revoke
        ),
    }


@login_required
@require_safe
def household_members(request):
    household = household_for_user(request.user)
    invitation_url = request.session.pop("new_invitation_url", None)
    return render(
        request,
        "households/household_members.html",
        household_members_context(household, invitation_url),
    )


@login_required
@require_safe
def settings_view(request):
    household_for_user(request.user)
    return render(request, "households/settings.html")


@login_required
@require_POST
def invitation_create(request):
    household = household_for_user(request.user)
    token = secrets.token_urlsafe(32)
    Invitation.objects.create(
        household=household,
        created_by=request.user,
        token_digest=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=timezone.now() + timedelta(days=7),
    )
    request.session["new_invitation_url"] = request.build_absolute_uri(
        reverse("invitation_accept", kwargs={"token": token})
    )
    messages.success(request, "Invitation link created. It can be used once within seven days.")
    return redirect("household_members")


@login_required
@require_POST
def invitation_revoke(request, invitation_id):
    household = household_for_user(request.user)
    invitation = get_object_or_404(
        Invitation,
        pk=invitation_id,
        household=household,
    )
    if invitation_is_usable(invitation):
        invitation.revoked_at = timezone.now()
        invitation.save(update_fields=("revoked_at",))
        messages.success(request, "Invitation revoked.")
    return redirect("household_members")


@login_required
@require_POST
def member_remove(request, membership_id):
    household = household_for_user(request.user)
    membership = get_object_or_404(
        Membership.objects.select_related("user"),
        pk=membership_id,
        household=household,
    )
    if membership.user_id == request.user.pk:
        messages.error(request, "You cannot remove your own household access.")
    else:
        username = membership.user.username

        def operation():
            with transaction.atomic():
                deleted, _ = Membership.objects.filter(
                    pk=membership.pk,
                    household=household,
                ).delete()
                if deleted == 0:
                    return "missing"
                if not Membership.objects.filter(household=household).exists():
                    raise LastMemberRemovalError()
            return "removed"

        try:
            outcome = run_with_sqlite_retry(operation)
        except LastMemberRemovalError:
            messages.error(request, "A household must keep at least one member.")
        else:
            if outcome == "removed":
                messages.success(
                    request, f"{username} no longer has household access."
                )
            else:
                messages.error(request, "That member is no longer in the household.")
    return redirect("household_members")


def claim_invitation(invitation, user):
    if Membership.objects.filter(user=user).exists():
        return False
    now = timezone.now()
    claimed = Invitation.objects.filter(
        pk=invitation.pk,
        revoked_at__isnull=True,
        consumed_at__isnull=True,
        expires_at__gt=now,
    ).update(consumed_at=now)
    if claimed != 1:
        return False
    Membership.objects.create(household=invitation.household, user=user)
    return True


def render_invitation_unavailable(request, reason="unavailable"):
    return render(
        request,
        "households/invitation_unavailable.html",
        {"reason": reason},
        status=410,
    )


@require_http_methods(["GET", "POST"])
def invitation_accept(request, token):
    digest = hashlib.sha256(token.encode()).hexdigest()
    invitation = (
        Invitation.objects.select_related("household", "created_by")
        .filter(token_digest=digest)
        .first()
    )
    if invitation is None or not invitation_is_usable(invitation):
        return render_invitation_unavailable(request, "unavailable")
    if request.user.is_authenticated and Membership.objects.filter(user=request.user).exists():
        return render_invitation_unavailable(request, "already_member")

    if request.user.is_authenticated:
        if request.method == "POST":
            with transaction.atomic():
                if not claim_invitation(invitation, request.user):
                    reason = (
                        "already_member"
                        if Membership.objects.filter(user=request.user).exists()
                        else "unavailable"
                    )
                    return render_invitation_unavailable(request, reason)
            messages.success(request, "You joined the household.")
            return redirect("schedule")
        return render(
            request,
            "households/invitation_accept.html",
            {"invitation": invitation, "form": None, "next": request.get_full_path()},
        )

    form = SignUpForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                if not Invitation.objects.filter(
                    pk=invitation.pk,
                    revoked_at__isnull=True,
                    consumed_at__isnull=True,
                    expires_at__gt=timezone.now(),
                ).update(consumed_at=timezone.now()):
                    return render_invitation_unavailable(request, "unavailable")
                user = form.save()
                Membership.objects.create(household=invitation.household, user=user)
        except IntegrityError:
            form.add_error(
                "username",
                "A user with that username already exists.",
            )
        else:
            login(request, user)
            messages.success(request, "You joined the household.")
            return redirect("schedule")
    return render(
        request,
        "households/invitation_accept.html",
        {"invitation": invitation, "form": form, "next": request.get_full_path()},
    )


@require_http_methods(["GET", "POST"])
def signup(request):
    if request.user.is_authenticated:
        return redirect("schedule")

    form = SignUpForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                user = form.save()
                household = Household.objects.create()
                Membership.objects.create(household=household, user=user)
        except IntegrityError:
            form.add_error(
                "username",
                "A user with that username already exists.",
            )
        else:
            login(request, user)
            messages.success(request, "Your household is ready.")
            return redirect("schedule")

    return render(request, "households/signup.html", {"form": form})


@login_required
@require_safe
def schedule(request):
    membership = get_object_or_404(
        Membership.objects.select_related("household"),
        user=request.user,
    )
    active_tasks = list(
        Task.objects.filter(
            household=membership.household,
            archived_at__isnull=True,
        )
        .select_related("category__parent")
        .prefetch_related("completions")
    )
    today = timezone.localdate()
    done_today_tasks = []
    remaining_tasks = []
    for task in active_tasks:
        completions = list(task.completions.all())
        add_task_summary(task, completions, today=today)
        today_completion = next(
            (
                completion
                for completion in completions
                if completion.completed_on == today
            ),
            None,
        )
        task.today_completion = today_completion
        task.completed_today = today_completion is not None
        if task.completed_today:
            done_today_tasks.append(task)
        else:
            remaining_tasks.append(task)

    done_today_tasks.sort(key=lambda task: (task.name.casefold(), task.pk))
    done_today_tasks.sort(
        key=lambda task: (
            task.today_completion.updated_at,
            task.today_completion.pk or 0,
        ),
        reverse=True,
    )
    remaining_tasks.sort(
        key=lambda task: (
            0 if task.last_completed_on is None else 1 if task.upcoming_date else 2,
            task.upcoming_date or today,
            task.name.casefold(),
            task.pk,
        )
    )
    tasks = [*done_today_tasks, *remaining_tasks]
    has_archived_tasks = Task.objects.filter(
        household=membership.household,
        archived_at__isnull=False,
    ).exists()
    return render(
        request,
        "households/schedule.html",
        {
            "household": membership.household,
            "tasks": tasks,
            "done_today_tasks": done_today_tasks,
            "remaining_tasks": remaining_tasks,
            "today": today,
            "next_path": request.get_full_path(),
            "has_archived_tasks": has_archived_tasks,
            "schedule_overview": format_schedule_overview(
                len(done_today_tasks), len(remaining_tasks)
            ),
            "has_suggested_tasks": any(
                task.suggested_date is not None for task in tasks
            ),
        },
    )


def shift_month(month_start, offset):
    month_index = (month_start.year - 1) * 12 + month_start.month - 1 + offset
    if not 0 <= month_index < 9999 * 12:
        return None
    year, month = divmod(month_index, 12)
    return date(year + 1, month + 1, 1)


WEEKDAYS = (
    "Sunday",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
)

ENTRY_KIND_ORDER = {"completed": 0, "scheduled": 1, "suggested": 2}


def month_from_query(value, today):
    try:
        year, month = value.split("-")
        if len(year) != 4 or len(month) != 2:
            raise ValueError
        return date(int(year), int(month), 1)
    except (AttributeError, TypeError, ValueError):
        return today.replace(day=1)


def calendar_weeks(selected_month, today, entries_by_date):
    weeks = []
    for day_numbers in month_calendar.Calendar(
        firstweekday=month_calendar.SUNDAY
    ).monthdayscalendar(selected_month.year, selected_month.month):
        week = []
        for day_number in day_numbers:
            if not day_number:
                week.append({"in_month": False, "entries": []})
                continue
            day = selected_month.replace(day=day_number)
            week.append(
                {
                    "date": day,
                    "in_month": True,
                    "is_today": day == today,
                    "entries": entries_by_date.get(day, []),
                }
            )
        weeks.append(week)
    return weeks


def calendar_query(selected_month, **params):
    values = {"month": f"{selected_month.year:04d}-{selected_month.month:02d}"}
    values.update({key: value for key, value in params.items() if value})
    return "?" + urlencode(values)


def filter_pk(value):
    try:
        pk = int(value)
    except (TypeError, ValueError):
        return None
    return pk if pk > 0 else None


def next_upcoming_dates(tasks, today, limit=3):
    grouped = defaultdict(list)
    for task in tasks:
        if task.archived_at is not None:
            continue
        if task.upcoming_date is not None and task.upcoming_date >= today:
            grouped[task.upcoming_date].append(task)
    return [
        {
            "date": upcoming_date,
            "entries": [
                {
                    "task": task,
                    "kind": task.upcoming_date_kind,
                    "kind_label": (
                        "Scheduled"
                        if task.upcoming_date_kind == "scheduled"
                        else "Suggested"
                    ),
                    "meta": "",
                }
                for task in sorted(
                    grouped[upcoming_date],
                    key=lambda task: (
                        0 if task.upcoming_date_kind == "scheduled" else 1,
                        task.name.casefold(),
                        task.pk,
                    ),
                )
            ],
        }
        for upcoming_date in sorted(grouped)[:limit]
    ]


def calendar_context(request, household, selected_month, today):
    last_day = selected_month.replace(
        day=month_calendar.monthrange(selected_month.year, selected_month.month)[1]
    )

    tasks = list(
        Task.objects.filter(
            household=household,
        )
        .select_related("category__parent")
        .prefetch_related("completions")
    )
    for task in tasks:
        add_task_summary(task, task.completions.all())
    tasks.sort(key=lambda task: (task.name.casefold(), task.pk))

    categories = list(household.task_categories.select_related("parent"))
    task_filter_id = filter_pk(request.GET.get("task"))
    category_filter_id = filter_pk(request.GET.get("category"))
    subcategory_filter_id = filter_pk(request.GET.get("subcategory"))
    selected_task = next((task for task in tasks if task.pk == task_filter_id), None)
    selected_category = next(
        (
            node
            for node in categories
            if node.pk == category_filter_id and node.parent_id is None
        ),
        None,
    )
    selected_subcategory = next(
        (
            node
            for node in categories
            if node.pk == subcategory_filter_id and node.parent_id is not None
        ),
        None,
    )

    active_filters = {}
    completion_filters = {}
    filter_status = ""
    filtered_tasks = tasks
    if selected_task is not None:
        filtered_tasks = [selected_task]
        active_filters["task"] = selected_task.pk
        completion_filters["task"] = selected_task
        filter_status = f"Showing {selected_task.name}"
    elif selected_subcategory is not None:
        filtered_tasks = [
            task for task in tasks if task.category_id == selected_subcategory.pk
        ]
        active_filters = {
            "category": selected_subcategory.parent_id,
            "subcategory": selected_subcategory.pk,
        }
        completion_filters["task__category"] = selected_subcategory
        filter_status = f"Showing {selected_subcategory.display_label}"
    elif selected_category is not None:
        category_ids = {
            node.pk for node in categories if node.parent_id == selected_category.pk
        }
        category_ids.add(selected_category.pk)
        filtered_tasks = [task for task in tasks if task.category_id in category_ids]
        active_filters["category"] = selected_category.pk
        completion_filters["task__category_id__in"] = category_ids
        filter_status = f"Showing {selected_category.label}"

    entries_by_date = defaultdict(list)
    undated_tasks = []
    for task in filtered_tasks:
        if task.archived_at is not None:
            continue
        if task.upcoming_date is None:
            undated_tasks.append(task)
        elif selected_month <= task.upcoming_date <= last_day:
            entries_by_date[task.upcoming_date].append(
                {
                    "task": task,
                    "kind": task.upcoming_date_kind,
                    "kind_label": (
                        "Scheduled"
                        if task.upcoming_date_kind == "scheduled"
                        else "Suggested"
                    ),
                    "meta": "",
                }
            )
    completions = Completion.objects.filter(
        task__household=household,
        completed_on__gte=selected_month,
        completed_on__lte=last_day,
    ).select_related("task", "attributed_to")
    if completion_filters:
        completions = completions.filter(**completion_filters)
    for completion in completions.order_by("completed_on", "task__name", "pk"):
        entries_by_date[completion.completed_on].append(
            {
                "task": completion.task,
                "kind": "completed",
                "kind_label": "Completed",
                "archived": completion.task.archived_at is not None,
                "has_note": bool(completion.note),
                "meta": (
                    f"Recorded by {completion.attributed_to.username}"
                    if completion.attributed_to_id
                    else ""
                ),
            }
        )
    for entries in entries_by_date.values():
        entries.sort(
            key=lambda entry: (
                ENTRY_KIND_ORDER.get(entry["kind"], 3),
                entry["task"].name.casefold(),
                entry["task"].pk,
            )
        )

    weeks = calendar_weeks(selected_month, today, entries_by_date)
    days = [
        day for week in weeks for day in week if day["in_month"] and day["entries"]
    ]

    used_roots = {}
    used_subcategories = {}
    for task in tasks:
        node = task.category
        if node is None:
            continue
        root = node.parent if node.parent_id else node
        used_roots[root.pk] = root
        if node.parent_id:
            used_subcategories[node.pk] = node
    sorted_roots = sorted(
        used_roots.values(), key=lambda node: (node.label.casefold(), node.pk)
    )
    category_links = [
        {
            "label": root.label,
            "url": calendar_query(selected_month, category=root.pk),
            "selected": selected_task is None
            and selected_subcategory is None
            and selected_category is not None
            and root.pk == selected_category.pk,
            "ancestor": selected_task is None
            and selected_subcategory is not None
            and root.pk == selected_subcategory.parent_id,
        }
        for root in sorted_roots
    ]
    subcategory_links = [
        {
            "label": node.label,
            "url": calendar_query(
                selected_month,
                category=node.parent_id,
                subcategory=node.pk,
            ),
            "selected": selected_task is None
            and selected_subcategory is not None
            and node.pk == selected_subcategory.pk,
        }
        for node in sorted(
            (
                node
                for node in used_subcategories.values()
                if selected_category is None or node.parent_id == selected_category.pk
            ),
            key=lambda node: (
                node.parent.label.casefold(),
                node.label.casefold(),
                node.pk,
            ),
        )
    ]

    active_tasks = [task for task in tasks if task.archived_at is None]
    if not active_tasks:
        undated_empty_note = "No active tasks yet."
    elif filter_status and not undated_tasks:
        undated_empty_note = "No undated tasks match this filter."
    else:
        undated_empty_note = "Every active task has a scheduled or suggested date."

    next_dates = next_upcoming_dates(filtered_tasks, today)
    jump_month = None
    jump_url = None
    future_dates = sorted(
        {
            task.upcoming_date
            for task in filtered_tasks
            if task.archived_at is None
            and task.upcoming_date is not None
            and task.upcoming_date >= today
            and task.upcoming_date > last_day
        }
    )
    if not days and future_dates:
        jump_month = future_dates[0].replace(day=1)
        jump_url = calendar_query(jump_month, **active_filters)

    has_archived_entries = any(
        entry.get("archived")
        for entries in entries_by_date.values()
        for entry in entries
    )
    has_note_entries = any(
        entry.get("has_note")
        for entries in entries_by_date.values()
        for entry in entries
    )
    current_month = today.replace(day=1)
    current_month_url = (
        calendar_query(current_month, **active_filters)
        if selected_month != current_month
        else None
    )

    previous_month = shift_month(selected_month, -1)
    next_month = shift_month(selected_month, 1)
    return {
        "previous_month_url": (
            calendar_query(previous_month, **active_filters)
            if previous_month
            else None
        ),
        "next_month_url": (
            calendar_query(next_month, **active_filters)
            if next_month
            else None
        ),
        "weeks": weeks,
        "days": days,
        "empty_note": (
            f"No completions, scheduled dates, or suggested dates in "
            f"{selected_month.strftime('%B %Y')}."
        ),
        "jump_month": jump_month,
        "jump_url": jump_url,
        "agenda_title": "Activity",
        "next_dates": next_dates,
        "today": today,
        "undated_tasks": undated_tasks,
        "undated_empty_note": undated_empty_note,
        "category_links": category_links,
        "subcategory_links": subcategory_links,
        "filter_status": filter_status,
        "filter_active": bool(filter_status),
        "all_tasks_url": calendar_query(selected_month),
        "task_links": [
            {
                "label": task.name,
                "url": calendar_query(selected_month, task=task.pk),
                "selected": selected_task is not None
                and task.pk == selected_task.pk,
                "archived": task.archived_at is not None,
            }
            for task in tasks
        ],
        "has_archived_entries": has_archived_entries,
        "has_note_entries": has_note_entries,
        "has_any_tasks": bool(tasks),
        "current_month_url": current_month_url,
    }


@login_required
@require_safe
def calendar(request):
    household = household_for_user(request.user)
    today = timezone.localdate()
    selected_month = month_from_query(request.GET.get("month"), today)
    context = calendar_context(request, household, selected_month, today)
    context.update(
        {
            "selected_month": selected_month,
            "weekdays": WEEKDAYS,
            "calendar_next": request.get_full_path(),
        }
    )
    return render(request, "households/calendar.html", context)


@login_required
@require_http_methods(["GET", "POST"])
def task_create(request):
    membership = get_object_or_404(Membership.objects.select_related("household"), user=request.user)
    form = TaskForm(request.POST or None, household=membership.household)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Task added to your household schedule.")
        return redirect("schedule")
    return render(
        request,
        "households/task_form.html",
        {
            "form": form,
            "page_title": "Add a care task",
            "intro": "Add a shared record of when this care task was last done and how its next date is tracked.",
            "submit_label": "Save task",
            "next": "",
            "cancel_url": reverse("schedule"),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def task_edit(request, task_id):
    membership = get_object_or_404(Membership.objects.select_related("household"), user=request.user)
    task = get_object_or_404(
        Task,
        pk=task_id,
        household=membership.household,
        archived_at__isnull=True,
    )
    next_url = safe_next_url(request)
    form = TaskForm(
        request.POST or None,
        instance=task,
        household=membership.household,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Task updated.")
        return redirect_with_safe_next(next_url, "schedule")
    return render(
        request,
        "households/task_form.html",
        {
            "form": form,
            "page_title": "Edit care task",
            "intro": "Update how this care task is named, scheduled, or classified.",
            "submit_label": "Save changes",
            "next": next_url or "",
            "cancel_url": next_url or reverse("schedule"),
        },
    )


@login_required
@require_POST
def task_archive(request, task_id):
    membership = get_object_or_404(Membership.objects.select_related("household"), user=request.user)
    task = get_object_or_404(
        Task,
        pk=task_id,
        household=membership.household,
        archived_at__isnull=True,
    )
    task.archived_at = timezone.now()
    task.save(update_fields=("archived_at",))
    messages.success(request, "Task archived.")
    return redirect("schedule")


@login_required
@require_safe
def archived_tasks(request):
    membership = get_object_or_404(Membership.objects.select_related("household"), user=request.user)
    tasks = list(
        Task.objects.filter(
            household=membership.household,
            archived_at__isnull=False,
        )
        .select_related("category__parent")
        .prefetch_related("completions")
    )
    for task in tasks:
        add_task_summary(task, task.completions.all())
    return render(
        request,
        "households/archived_tasks.html",
        {"tasks": tasks},
    )


@login_required
@require_POST
def task_restore(request, task_id):
    membership = get_object_or_404(Membership.objects.select_related("household"), user=request.user)
    task = get_object_or_404(
        Task,
        pk=task_id,
        household=membership.household,
        archived_at__isnull=False,
    )
    task.archived_at = None
    task.save(update_fields=("archived_at",))
    messages.success(request, "Task restored.")
    return redirect("schedule")


@login_required
@require_safe
def task_detail(request, task_id):
    household = household_for_user(request.user)
    task = get_object_or_404(
        Task.objects.select_related("category__parent"),
        pk=task_id,
        household=household,
    )
    completions = list(
        task.completions.select_related("attributed_to").prefetch_related(
            "revisions__changed_by",
            "revisions__previous_attributed_to",
            "revisions__new_attributed_to",
        )
    )
    today = timezone.localdate()
    add_task_summary(task, completions, today=today)
    total_completions = len(completions)
    for index, completion in enumerate(completions):
        revisions = list(completion.revisions.all())
        completion.visible_revisions = revisions
        completion.has_revisions = bool(revisions)
        completion.latest_undoable_revision = next(
            (revision for revision in revisions if revision.undone_at is None),
            None,
        )
        completion.relative_label = format_relative_days(
            (today - completion.completed_on).days
        )
        if index + 1 < total_completions:
            gap_days = (
                completion.completed_on - completions[index + 1].completed_on
            ).days
            completion.gap_label = (
                "1 day after previous"
                if gap_days == 1
                else f"{gap_days} days after previous"
            )
        elif total_completions > 1:
            completion.gap_label = "First recorded"
        else:
            completion.gap_label = ""
    rhythm_strip = build_rhythm_strip(task, completions)
    next_url = safe_next_url(request)
    if task.archived_at:
        default_back_url = reverse("archived_tasks")
        default_back_label = "Back to archived tasks"
    else:
        default_back_url = reverse("schedule")
        default_back_label = "Back to care tasks"
    if next_url:
        back_url = next_url
        if urlsplit(next_url).path.startswith(reverse("calendar")):
            back_label = "Back to calendar"
        else:
            back_label = default_back_label
    else:
        back_url = default_back_url
        back_label = default_back_label
    return render(
        request,
        "households/task_detail.html",
        {
            "task": task,
            "completions": completions,
            "next": next_url or "",
            "back_url": back_url,
            "back_label": back_label,
            "rhythm_strip": rhythm_strip,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def completion_create(request, task_id):
    household = household_for_user(request.user)
    task = get_object_or_404(
        Task,
        pk=task_id,
        household=household,
        archived_at__isnull=True,
    )
    next_url = safe_next_url(request)

    def operation():
        post_data = request.POST
        if request.method == "POST" and request.POST.get("log_today") == "1":
            post_data = request.POST.copy()
            post_data["completed_on"] = timezone.localdate().isoformat()
        form = CompletionForm(
            post_data or None,
            task=task,
            household=household,
            current_user=request.user,
        )
        if request.method == "POST" and form.is_valid():
            completion = form.save(commit=False)
            completion.task = task
            try:
                with transaction.atomic():
                    completion.save()
            except IntegrityError:
                if not Completion.objects.filter(
                    task=task, completed_on=completion.completed_on
                ).exists():
                    raise
                form.add_error(
                    "completed_on", "A completion already exists on this date."
                )
                return {"form": form, "saved": False}
            return {"form": form, "saved": True}
        return {"form": form, "saved": False}

    result = run_with_sqlite_retry(operation)
    form = result["form"]
    if result["saved"]:
        if request.POST.get("log_today") == "1":
            messages.success(request, f"Completion recorded for {task.name}.")
        else:
            messages.success(request, "Completion recorded.")
        return redirect_with_safe_next(
            next_url,
            "task_detail",
            task_id=task.pk,
        )
    intro = (
        "Record the date this task was done, who did it, an optional next date, and an optional note to remember context."
        if form.show_next_date
        else "Record the date this task was done, who did it, and an optional note to remember context."
    )
    return render(
        request,
        "households/completion_form.html",
        {
            "form": form,
            "task": task,
            "page_title": "Log completion",
            "intro": intro,
            "submit_label": "Save completion",
            "next": next_url or "",
            "cancel_url": next_url or reverse("task_detail", args=[task.pk]),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def completion_edit(request, task_id, completion_id):
    household = household_for_user(request.user)
    task = get_object_or_404(Task, pk=task_id, household=household)
    next_url = safe_next_url(request)

    def operation():
        with transaction.atomic():
            if request.method == "POST":
                Completion.objects.filter(pk=completion_id, task=task).update(
                    updated_at=F("updated_at")
                )
            completion = get_object_or_404(
                Completion.objects.select_related("attributed_to"),
                pk=completion_id,
                task=task,
            )
            previous_completed_on = completion.completed_on
            previous_attributed_to = completion.attributed_to
            previous_attributed_to_id = completion.attributed_to_id
            previous_note = normalize_completion_note(completion.note)
            previous_next_date = completion.next_date
            form = CompletionForm(
                request.POST or None,
                instance=completion,
                task=task,
                household=household,
                current_user=request.user,
            )
            if request.method == "POST" and form.is_valid():
                corrected = form.save(commit=False)
                changes = (
                    previous_completed_on != corrected.completed_on
                    or previous_attributed_to_id != corrected.attributed_to_id
                    or previous_note != corrected.note
                    or previous_next_date != corrected.next_date
                )
                if changes:
                    try:
                        with transaction.atomic():
                            corrected.save()
                    except IntegrityError:
                        if not (
                            Completion.objects.filter(
                                task=task, completed_on=corrected.completed_on
                            )
                            .exclude(pk=completion.pk)
                            .exists()
                        ):
                            raise
                        form.add_error(
                            "completed_on",
                            "A completion already exists on this date.",
                        )
                        return {"form": form, "saved": False, "changed": False}
                    CompletionRevision.objects.create(
                        completion=completion,
                        previous_completed_on=previous_completed_on,
                        previous_attributed_to=previous_attributed_to,
                        previous_note=previous_note,
                        previous_next_date=previous_next_date,
                        new_completed_on=corrected.completed_on,
                        new_attributed_to=corrected.attributed_to,
                        new_note=corrected.note,
                        new_next_date=corrected.next_date,
                        changed_by=request.user,
                    )
                return {"form": form, "saved": True, "changed": changes}
            return {"form": form, "saved": False, "changed": False}

    result = run_with_sqlite_retry(operation)
    form = result["form"]
    if result["saved"]:
        if result["changed"]:
            messages.success(request, "Completion corrected.")
        else:
            messages.info(request, "No changes to save.")
        return redirect_with_safe_next(
            next_url,
            "task_detail",
            task_id=task.pk,
        )
    intro = (
        "Adjust the date, attribution, next date, or note for this completion."
        if form.show_next_date
        else "Adjust the date, attribution, or note for this completion."
    )
    return render(
        request,
        "households/completion_form.html",
        {
            "form": form,
            "task": task,
            "page_title": "Correct completion",
            "intro": intro,
            "submit_label": "Save correction",
            "next": next_url or "",
            "cancel_url": next_url or reverse("task_detail", args=[task.pk]),
        },
    )


@login_required
@require_POST
def completion_undo(request, task_id, completion_id, revision_id):
    household = household_for_user(request.user)
    task = get_object_or_404(Task, pk=task_id, household=household)
    next_url = safe_next_url(request)

    def operation():
        with transaction.atomic():
            Completion.objects.filter(pk=completion_id, task=task).update(
                updated_at=F("updated_at")
            )
            completion = get_object_or_404(Completion, pk=completion_id, task=task)
            revision = get_object_or_404(
                CompletionRevision,
                pk=revision_id,
                completion=completion,
                undone_at__isnull=True,
            )
            latest_revision = completion.revisions.filter(
                undone_at__isnull=True
            ).first()
            if latest_revision != revision:
                return "error", "Undo the most recent correction first."
            if Completion.objects.filter(
                task=task,
                completed_on=revision.previous_completed_on,
            ).exclude(pk=completion.pk).exists():
                return (
                    "error",
                    "That date already has a completion and cannot be restored.",
                )

            completion.completed_on = revision.previous_completed_on
            completion.attributed_to = revision.previous_attributed_to
            completion.note = revision.previous_note
            completion.next_date = revision.previous_next_date
            try:
                with transaction.atomic():
                    completion.save(
                        update_fields=(
                            "completed_on",
                            "attributed_to",
                            "note",
                            "next_date",
                            "updated_at",
                        )
                    )
            except IntegrityError:
                if not Completion.objects.filter(
                    task=task,
                    completed_on=revision.previous_completed_on,
                ).exclude(pk=completion.pk).exists():
                    raise
                return (
                    "error",
                    "That date already has a completion and cannot be restored.",
                )
            revision.undone_at = timezone.now()
            revision.save(update_fields=("undone_at",))
            return "success", "Correction undone."

    outcome, message = run_with_sqlite_retry(operation)
    if outcome == "success":
        messages.success(request, message)
    else:
        messages.error(request, message)
    return redirect_with_safe_next(
        next_url,
        "task_detail",
        task_id=task.pk,
    )


@require_safe
def offline(request):
    return HttpResponse(
        render_to_string("households/offline.html"),
        content_type="text/html; charset=utf-8",
    )


@require_safe
def service_worker(request):
    worker_path = Path(settings.BASE_DIR) / "static" / "households" / "service-worker.js"
    response = HttpResponse(
        worker_path.read_text(encoding="utf-8"),
        content_type="application/javascript",
    )
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response
