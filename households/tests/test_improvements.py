import hashlib
import json
import os
import re
import struct
from datetime import date, datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from django import forms
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models.query import QuerySet
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from homecycle.settings import resolve_time_zone
from households.forms import (
    AccessibleFormMixin,
    CompletionForm,
    HomeCycleAuthenticationForm,
    SignUpForm,
    TaskForm,
)
from households.models import (
    Completion,
    CompletionRevision,
    Household,
    Invitation,
    Membership,
    Task,
    TaskCategory,
)
from households.views import (
    add_task_summary,
    build_rhythm_strip,
    format_day_count,
    format_schedule_overview,
)


class SettingsTimezoneTests(TestCase):
    def test_resolve_time_zone_default_and_env(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(resolve_time_zone(), "UTC")
        with patch.dict(os.environ, {"HOUSEHOLD_TIMEZONE": "Asia/Manila"}, clear=True):
            self.assertEqual(resolve_time_zone(), "Asia/Manila")
        with patch.dict(os.environ, {"HOUSEHOLD_TIMEZONE": ""}, clear=True):
            self.assertEqual(resolve_time_zone(), "UTC")
        with patch.dict(os.environ, {"HOUSEHOLD_TIMEZONE": "   "}, clear=True):
            self.assertEqual(resolve_time_zone(), "UTC")
        with patch.dict(os.environ, {"HOUSEHOLD_TIMEZONE": " Asia/Manila "}, clear=True):
            self.assertEqual(resolve_time_zone(), "Asia/Manila")
        self.assertEqual(resolve_time_zone(" Europe/London "), "Europe/London")

    def test_resolve_time_zone_rejects_invalid_zone(self):
        for value in (
            "Not/A_Real_Zone",
            "/UTC",
            "Asia/Manila/",
            "../UTC",
            "Asia//Manila",
        ):
            with self.subTest(value=value):
                with self.assertRaises(RuntimeError):
                    resolve_time_zone(value)
        with patch.dict(os.environ, {"HOUSEHOLD_TIMEZONE": "/UTC"}, clear=True):
            with self.assertRaises(RuntimeError):
                resolve_time_zone()

    def test_resolve_time_zone_explicit_empty_string_raises(self):
        with self.assertRaises(RuntimeError):
            resolve_time_zone("")
        with self.assertRaises(RuntimeError):
            resolve_time_zone("   ")


class TimezoneBoundaryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="tz-member")
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.task = Task.objects.create(
            household=self.household,
            name="Evening care",
            target_interval_days=3,
        )

    @override_settings(TIME_ZONE="Asia/Manila")
    def test_localdate_boundary_affects_elapsed_time_and_future_validation(self):
        utc_instant = datetime(2026, 1, 1, 16, 30, tzinfo=dt_timezone.utc)
        with patch("django.utils.timezone.now", return_value=utc_instant):
            self.assertEqual(timezone.localdate(), date(2026, 1, 2))
            summary = add_task_summary(self.task, [date(2026, 1, 1)])
            self.assertEqual(summary.days_since_last_completed, 1)
            self.assertEqual(summary.suggested_date, date(2026, 1, 4))

            form = CompletionForm(
                {"completed_on": "2026-01-02", "attributed_to": ""},
                task=self.task,
                household=self.household,
                current_user=self.user,
            )
            self.assertTrue(form.is_valid(), form.errors)
            future_form = CompletionForm(
                {"completed_on": "2026-01-03", "attributed_to": ""},
                task=self.task,
                household=self.household,
                current_user=self.user,
            )
            self.assertFalse(future_form.is_valid())
            self.assertIn("cannot be in the future", future_form.errors["completed_on"][0])


class InvitationLoginNextTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="Owner-pass-42!")
        self.household = Household.objects.create()
        Membership.objects.create(user=self.owner, household=self.household)
        self.existing = User.objects.create_user(
            username="existing-member",
            password="Existing-pass-42!",
        )
        self.token = "invite-token"
        Invitation.objects.create(
            household=self.household,
            created_by=self.owner,
            token_digest=hashlib.sha256(self.token.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(days=7),
        )
        self.invite_path = reverse("invitation_accept", kwargs={"token": self.token})

    def test_invitation_offers_sign_in_with_next_and_returns_to_acceptance(self):
        response = self.client.get(self.invite_path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["next"], self.invite_path)
        html = response.content.decode()
        self.assertIn("Already have an account?", html)
        self.assertRegex(html, r'href="/login/\?next=[^"]+"')

        login_path = f"{reverse('login')}?next={quote(self.invite_path, safe='')}"
        login_page = self.client.get(login_path)
        self.assertEqual(login_page.status_code, 200)
        self.assertContains(login_page, 'name="next"')
        self.assertContains(login_page, f'value="{self.invite_path}"')

        login_response = self.client.post(
            reverse("login"),
            {
                "username": "existing-member",
                "password": "Existing-pass-42!",
                "next": self.invite_path,
            },
        )
        self.assertRedirects(login_response, self.invite_path)
        accept_page = self.client.get(self.invite_path)
        self.assertEqual(accept_page.status_code, 200)
        self.assertContains(accept_page, "Join household")

        join_response = self.client.post(self.invite_path)
        self.assertRedirects(join_response, reverse("schedule"))
        self.assertTrue(
            Membership.objects.filter(user=self.existing, household=self.household).exists()
        )
        self.assertEqual(self.client.session.get("_auth_user_id"), str(self.existing.pk))


class DuplicateRaceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="race-member")
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.task = Task.objects.create(household=self.household, name="Race task")
        self.today = timezone.localdate()
        self.completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
        )
        self.client.force_login(self.user)

    def test_edit_duplicate_date_race_returns_form_error_without_revision(self):
        target = self.today - timedelta(days=2)
        original_valid = CompletionForm.is_valid

        def validate_then_conflict(form):
            valid = original_valid(form)
            if valid and form.data.get("completed_on") == target.isoformat():
                Completion.objects.create(task=self.task, completed_on=target)
            return valid

        with patch.object(CompletionForm, "is_valid", validate_then_conflict):
            response = self.client.post(
                reverse(
                    "completion_edit",
                    args=[self.task.pk, self.completion.pk],
                ),
                {"completed_on": target.isoformat(), "attributed_to": ""},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["form"].errors["completed_on"],
            ["A completion already exists on this date."],
        )
        self.completion.refresh_from_db()
        self.assertEqual(self.completion.completed_on, self.today)
        self.assertFalse(CompletionRevision.objects.exists())
        self.assertEqual(self.task.completions.count(), 2)

    def _move_completion_and_get_revision(self, moved):
        self.client.post(
            reverse("completion_edit", args=[self.task.pk, self.completion.pk]),
            {"completed_on": moved.isoformat(), "attributed_to": ""},
        )
        return CompletionRevision.objects.get(completion=self.completion)

    def test_undo_duplicate_date_race_returns_error_message(self):
        moved = self.today - timedelta(days=1)
        revision = self._move_completion_and_get_revision(moved)
        # Simulate a conflicting completion existing on the restore date; the
        # first exists() check is forced to miss the race, then the save hits
        # the unique constraint and the handler rechecks.
        Completion.objects.create(task=self.task, completed_on=self.today)
        original_exists = QuerySet.exists

        def exists_during_race(queryset):
            if queryset.model is Completion:
                exists_during_race.completion_calls += 1
                if exists_during_race.completion_calls == 1:
                    return False
            return original_exists(queryset)

        exists_during_race.completion_calls = 0
        with patch.object(QuerySet, "exists", exists_during_race):
            response = self.client.post(
                reverse(
                    "completion_undo",
                    args=[self.task.pk, self.completion.pk, revision.pk],
                ),
                follow=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "That date already has a completion and cannot be restored.",
        )
        self.completion.refresh_from_db()
        revision.refresh_from_db()
        self.assertEqual(self.completion.completed_on, moved)
        self.assertIsNone(revision.undone_at)

    def test_undo_integrity_error_without_conflict_is_reraised(self):
        moved = self.today - timedelta(days=1)
        revision = self._move_completion_and_get_revision(moved)
        with patch.object(
            Completion,
            "save",
            side_effect=IntegrityError("forced integrity failure"),
        ):
            with self.assertRaises(IntegrityError):
                self.client.post(
                    reverse(
                        "completion_undo",
                        args=[self.task.pk, self.completion.pk, revision.pk],
                    )
                )


class ArchivedDetailTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="archive-member")
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.task = Task.objects.create(
            household=self.household,
            name="Archived care",
            target_interval_days=5,
        )
        Completion.objects.create(
            task=self.task,
            completed_on=timezone.localdate(),
        )
        self.client.force_login(self.user)

    def test_archive_list_links_history_and_archived_detail_hides_suggestion_and_restores(self):
        self.client.post(reverse("task_archive", args=[self.task.pk]))
        listing = self.client.get(reverse("archived_tasks"))
        self.assertContains(listing, reverse("task_detail", args=[self.task.pk]))
        self.assertContains(listing, "View history")
        self.assertContains(listing, "Restore task")

        detail = self.client.get(reverse("task_detail", args=[self.task.pk]))
        self.assertContains(detail, "Archived task")
        self.assertContains(detail, "Back to archived tasks")
        self.assertContains(detail, "Restore task")
        self.assertNotContains(detail, "Suggested next date")
        self.assertNotContains(detail, "Log completion")

        restore = self.client.post(reverse("task_restore", args=[self.task.pk]))
        self.assertRedirects(restore, reverse("schedule"))
        self.task.refresh_from_db()
        self.assertIsNone(self.task.archived_at)


class PublicPwaAndAssetTests(TestCase):
    def test_offline_page_is_public(self):
        response = self.client.get(reverse("offline"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You are offline")
        self.assertContains(response, 'rel="apple-touch-icon"')
        self.assertNotIn("Cookie", response.get("Vary", ""))

    def test_offline_page_is_context_free_for_authenticated_clients(self):
        user = User.objects.create_user(username="offline-user", password="Offline-pass-42!")
        household = Household.objects.create()
        Membership.objects.create(user=user, household=household)
        self.client.force_login(user)
        create_response = self.client.post(reverse("invitation_create"))
        self.assertEqual(create_response.status_code, 302)

        offline_response = self.client.get(reverse("offline"))
        self.assertEqual(offline_response.status_code, 200)
        html = offline_response.content.decode()
        self.assertNotIn("offline-user", html)
        self.assertNotIn("csrfmiddlewaretoken", html)
        self.assertNotIn("Invitation link created", html)
        self.assertNotIn("Cookie", offline_response.get("Vary", ""))
        self.assertNotIn("Sign out", html)

        members_response = self.client.get(reverse("household_members"))
        self.assertEqual(members_response.status_code, 200)
        self.assertContains(members_response, "Invitation link created")

    def test_service_worker_is_root_scoped_and_serves_offline_strategy(self):
        response = self.client.get("/service-worker.js")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Service-Worker-Allowed"], "/")
        self.assertIn("application/javascript", response["Content-Type"])
        body = response.content.decode()
        self.assertIn("/offline/", body)
        self.assertIn("navigate", body)
        self.assertIn("caches.match(request)", body)
        self.assertIn('credentials: "omit"', body)
        self.assertIn("503", body)
        self.assertIn("event.waitUntil", body)
        self.assertIn("addAll(PRECACHE_REQUESTS)", body)
        self.assertIn("cache.put(request, copy)", body)

    def test_manifest_has_png_icons_and_base_has_metadata(self):
        manifest_path = (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "manifest.json"
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        png_icons = [
            icon
            for icon in manifest["icons"]
            if icon["type"] == "image/png"
        ]
        self.assertTrue(
            any(icon["sizes"] == "192x192" for icon in png_icons)
        )
        self.assertTrue(
            any(
                icon["sizes"] == "512x512"
                and icon["purpose"] == "any"
                for icon in png_icons
            )
        )
        self.assertTrue(
            any(
                icon["sizes"] == "512x512"
                and icon["purpose"] == "maskable"
                and icon["src"].endswith("icon-512-maskable.png")
                for icon in png_icons
            )
        )
        self.assertTrue(any(icon["type"] == "image/svg+xml" for icon in manifest["icons"]))
        static_dir = manifest_path.parent
        png_dimensions = {
            Path(icon["src"]).name: tuple(
                int(part) for part in icon["sizes"].split("x")
            )
            for icon in png_icons
        }
        for name in (
            "icon-192.png",
            "icon-512.png",
            "icon-512-maskable.png",
            "apple-touch-icon.png",
        ):
            png_path = static_dir / name
            self.assertTrue(png_path.is_file())
            data = png_path.read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(data[12:16], b"IHDR")
            width, height = struct.unpack(">II", data[16:24])
            expected = png_dimensions.get(name, (180, 180))
            self.assertEqual((width, height), expected)
            # PNG IHDR color type 2 means opaque RGB with no alpha channel.
            self.assertEqual(data[25], 2)

        self.assertEqual(manifest["background_color"], "#f5f4ef")
        self.assertEqual(manifest["theme_color"], "#f5f4ef")
        page = self.client.get(reverse("signup"))
        self.assertContains(page, 'name="description"')
        self.assertContains(page, "apple-touch-icon")
        self.assertContains(page, "households/app.js")
        self.assertContains(page, '<meta name="theme-color" content="#f5f4ef">')
        self.assertContains(
            page,
            "households/fonts/instrument-sans-latin-wght.woff2",
        )
        self.assertNotIn(
            "instrument-sans-latin-ext-wght.woff2",
            page.content.decode(),
        )

    def test_self_hosted_fonts_and_csp_guards(self):
        static_dir = Path(__file__).resolve().parents[2] / "static" / "households"
        for name, min_bytes in (
            ("instrument-sans-latin-wght.woff2", 20000),
            ("instrument-sans-latin-ext-wght.woff2", 8000),
            ("OFL.txt", 3000),
        ):
            asset = static_dir / "fonts" / name
            self.assertTrue(asset.is_file(), name)
            self.assertGreaterEqual(asset.stat().st_size, min_bytes, name)

        css = (static_dir / "app.css").read_text(encoding="utf-8")
        self.assertEqual(css.count("@font-face"), 2)
        self.assertIn('font-family: "Instrument Sans";', css)
        self.assertIn("font-display: swap;", css)
        self.assertIn("unicode-range:", css)
        self.assertIn("fonts/instrument-sans-latin-wght.woff2", css)
        self.assertIn("fonts/instrument-sans-latin-ext-wght.woff2", css)
        self.assertNotIn("https://fonts.", css)

        sw = (static_dir / "service-worker.js").read_text(encoding="utf-8")
        self.assertIn('const CACHE_NAME = "homecycle-static-v6";', sw)
        for url in (
            "/static/households/fonts/instrument-sans-latin-wght.woff2",
            "/static/households/fonts/instrument-sans-latin-ext-wght.woff2",
            "/static/households/theme.js",
        ):
            self.assertIn(url, sw)

        manifest = json.loads(
            (static_dir / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["background_color"], "#f5f4ef")
        self.assertEqual(manifest["theme_color"], "#f5f4ef")

        templates_dir = (
            Path(__file__).resolve().parents[1] / "templates" / "households"
        )
        for name in ("base.html", "no_household.html", "offline.html"):
            markup = (templates_dir / name).read_text(encoding="utf-8")
            with self.subTest(template=name):
                self.assertIn('<meta name="theme-color" content="#f5f4ef">', markup)
                theme_script = (
                    "<script src=\"{% static 'households/theme.js' %}\"></script>"
                )
                self.assertIn(theme_script, markup)
                theme_script_tags = re.findall(
                    r"<script[^>]*theme\.js[^>]*>", markup
                )
                self.assertEqual(len(theme_script_tags), 1)
                self.assertNotIn("defer", theme_script_tags[0])
                self.assertNotIn("async", theme_script_tags[0])
                theme_script_index = markup.index(theme_script)
                self.assertLess(
                    markup.index('<meta name="theme-color" content="#f5f4ef">'),
                    theme_script_index,
                )
                self.assertLess(
                    theme_script_index,
                    markup.index(
                        "<link rel=\"stylesheet\" href=\"{% static 'households/app.css' %}\">"
                    ),
                )
                self.assertIn(
                    "<link rel=\"preload\" href=\"{% static 'households/fonts/instrument-sans-latin-wght.woff2' %}\" as=\"font\" type=\"font/woff2\" crossorigin>",
                    markup,
                )
                self.assertNotIn(
                    "instrument-sans-latin-ext-wght.woff2", markup
                )
                self.assertIn('{% include "households/_brand.html" %}', markup)

        for template in sorted(templates_dir.glob("*.html")):
            markup = template.read_text(encoding="utf-8")
            with self.subTest(template=template.name):
                self.assertNotIn("style=", markup)
                self.assertIsNone(
                    re.search(r"<script(?![^>]*\bsrc=)", markup),
                    template.name,
                )
                self.assertIsNone(
                    re.search(r"\son[a-z]+\s*=", markup), template.name
                )
                self.assertNotIn("https://fonts.", markup)
                self.assertNotIn("cdn.", markup)
                self.assertNotIn("unpkg.", markup)
                self.assertNotIn("jsdelivr", markup)
        self.assertNotIn("https://fonts.", css)

        nginx = (
            Path(__file__).resolve().parents[2]
            / "deploy"
            / "nginx"
            / "homecycle.conf.example"
        ).read_text(encoding="utf-8")
        self.assertIn("font-src 'self';", nginx)


class FormAndTemplateImprovementTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="form-member")
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.task = Task.objects.create(household=self.household, name="Care")
        self.client.force_login(self.user)

    def test_task_form_exposes_category_datalists_and_input_attributes(self):
        TaskCategory.resolve(self.household, "Dogs", "Bath")
        TaskCategory.resolve(self.household, "Motorcycle", "Gas")
        response = self.client.get(reverse("task_create"))
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.category_options, ["Dogs", "Motorcycle"])
        self.assertEqual(form.subcategory_options, ["Bath", "Gas"])
        html = response.content.decode()
        self.assertIn('<datalist id="category-suggestions">', html)
        self.assertIn('<datalist id="subcategory-suggestions">', html)
        self.assertIn('value="Dogs"', html)
        self.assertIn('value="Bath"', html)
        self.assertContains(response, 'inputmode="numeric"')
        self.assertContains(response, 'list="category-suggestions"')

    def test_signup_form_accessibility_attributes_and_invalid_focus_target(self):
        form = SignUpForm()
        self.assertNotIn("autofocus", form.fields["username"].widget.attrs)
        self.assertEqual(
            form.fields["username"].widget.attrs["autocomplete"], "username"
        )
        self.assertEqual(
            form.fields["username"].widget.attrs["spellcheck"], "false"
        )
        self.assertEqual(
            form.fields["username"].widget.attrs["autocapitalize"], "none"
        )
        login_form = HomeCycleAuthenticationForm()
        self.assertNotIn("autofocus", login_form.fields["username"].widget.attrs)
        self.assertEqual(
            login_form.fields["username"].widget.attrs["autocomplete"],
            "username",
        )

        self.client.logout()
        response = self.client.post(
            reverse("signup"),
            {
                "username": "new-member",
                "password1": "Sensible-care-pass-42!",
                "password2": "Different-care-pass-42!",
            },
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('aria-invalid="true"', html)
        self.assertIn(
            'aria-describedby="id_password1_helptext"',
            html,
        )
        self.assertIn('id="id_password1_helptext"', html)

    def test_task_edit_uses_context_intro_and_archive_confirm_and_danger_class(self):
        edit = self.client.get(reverse("task_edit", args=[self.task.pk]))
        self.assertContains(edit, "Update how this care task is named, scheduled, or classified.")
        self.assertContains(edit, "<title>Edit care task · HomeCycle</title>", html=True)
        self.assertNotContains(edit, "+ Add task")
        create = self.client.get(reverse("task_create"))
        self.assertContains(create, "<title>Add a care task · HomeCycle</title>", html=True)
        self.assertNotContains(create, "+ Add task")
        schedule = self.client.get(reverse("schedule"))
        html = schedule.content.decode()
        self.assertNotIn("data-confirm=", html)
        self.assertNotIn("Archive task", html)
        self.assertContains(schedule, "Log another date")
        self.assertNotContains(schedule, "See how long it has been since")
        self.assertNotIn(
            "Suggested dates are estimates, not deadlines.", html
        )
        self.task.target_interval_days = 7
        self.task.save(update_fields=["target_interval_days"])
        Completion.objects.create(
            task=self.task,
            completed_on=timezone.localdate() - timedelta(days=2),
        )
        suggested = self.client.get(reverse("schedule"))
        self.assertEqual(
            suggested.content.decode().count(
                "Suggested dates are estimates, not deadlines."
            ),
            1,
        )
        detail = self.client.get(reverse("task_detail", args=[self.task.pk]))
        detail_html = detail.content.decode()
        self.assertIn('<section class="task-lifecycle"', detail_html)
        self.assertIn('<details class="archive-confirm">', detail_html)
        self.assertNotIn("data-confirm=", detail_html)
        self.assertIn("button-danger", detail_html)
        self.assertContains(detail, "Archive task")
        self.assertContains(detail, "Confirm archive")
        self.assertContains(detail, "data-close-details")
        self.assertNotIn("+ Add task", detail_html)

    def test_calendar_filters_are_before_calendar_and_heading_hierarchy(self):
        TaskCategory.resolve(self.household, "Dogs", "Bath")
        self.task.category = TaskCategory.resolve(self.household, "Dogs", "Bath")
        self.task.save()
        response = self.client.get(reverse("calendar"), {"task": self.task.pk})
        html = response.content.decode()
        self.assertLess(
            html.index('class="calendar-filters"'),
            html.index('class="calendar-main"'),
        )
        self.assertEqual(html.count("Showing Care"), 1)
        summary_match = re.search(r"<summary>(.*?)</summary>", html, re.S)
        self.assertIsNotNone(summary_match)
        self.assertIn("Showing Care", summary_match.group(1))
        self.assertNotIn(
            '<p class="filter-status">', html
        )
        self.assertIn("<h2>Categories</h2>", html)
        self.assertNotIn("<h3>Categories</h3>", html)

    def test_invalid_calendar_filters_are_ignored(self):
        Completion.objects.create(task=self.task, completed_on=timezone.localdate())
        response = self.client.get(
            reverse("calendar"),
            {"task": "nope", "category": "-3", "subcategory": "99999"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["filter_status"], "")
        entries = [
            entry
            for day in response.context["days"]
            for entry in day["entries"]
        ]
        self.assertTrue(entries)

    def test_archive_message_uses_success_css_class(self):
        response = self.client.post(
            reverse("task_archive", args=[self.task.pk]),
            follow=True,
        )
        self.assertContains(response, 'class="messages" aria-live="polite" tabindex="-1"')
        self.assertContains(response, 'class="message message-success"')

    def test_accessibility_mixin_uses_prefixed_field_ids(self):
        form = SignUpForm(
            {
                "join-username": "prefixed-user",
                "join-password1": "Sensible-care-pass-42!",
                "join-password2": "Different-care-pass-42!",
            },
            prefix="join",
        )
        self.assertFalse(form.is_valid())
        password2 = form["password2"]
        self.assertEqual(password2.auto_id, "id_join-password2")
        self.assertEqual(password2.id_for_label, "id_join-password2")
        self.assertEqual(
            password2.field.widget.attrs.get("aria-invalid"),
            "true",
        )
        described_by = password2.field.widget.attrs.get("aria-describedby", "")
        self.assertIn("id_join-password2_error", described_by)
        self.assertNotIn("id_password2_error", described_by)

    def test_duplicate_username_race_returns_form_error_without_household(self):
        existing = User.objects.create_user(
            username="raced-signup",
            password="Raced-pass-42!",
        )
        self.client.logout()

        def skip_uniqueness_check(form):
            return form.cleaned_data["username"]

        with patch.object(
            SignUpForm,
            "clean_username",
            skip_uniqueness_check,
        ):
            response = self.client.post(
                reverse("signup"),
                {
                    "username": "raced-signup",
                    "password1": "Sensible-care-pass-42!",
                    "password2": "Sensible-care-pass-42!",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A user with that username already exists.")
        self.assertEqual(Household.objects.count(), 1)
        self.assertEqual(
            User.objects.filter(username="raced-signup").count(),
            1,
        )
        self.assertEqual(existing.username, "raced-signup")

    def test_member_remove_rolls_back_if_last_member_guard_fails(self):
        other = User.objects.create_user(
            username="last-member-race",
            password="Raced-pass-42!",
        )
        membership = Membership.objects.create(
            user=other,
            household=self.household,
        )
        original_exists = QuerySet.exists

        def exists_without_remaining_member(queryset):
            if (
                queryset.model is Membership
                and "Membership.household" in str(queryset.query.where)
            ):
                return False
            return original_exists(queryset)

        with patch.object(
            QuerySet,
            "exists",
            exists_without_remaining_member,
        ):
            response = self.client.post(
                reverse("member_remove", args=[membership.pk]),
                follow=True,
            )
        self.assertContains(response, "A household must keep at least one member.")
        self.assertTrue(Membership.objects.filter(pk=membership.pk).exists())
        self.assertEqual(
            Membership.objects.filter(household=self.household).count(),
            2,
        )

    def test_anonymous_invitation_duplicate_username_race_keeps_invitation_unused(self):
        token = "race-invitation-token"
        invitation = Invitation.objects.create(
            household=self.household,
            created_by=self.user,
            token_digest=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(days=7),
        )
        User.objects.create_user(
            username="raced-invitee",
            password="Raced-pass-42!",
        )
        self.client.logout()

        with patch.object(
            SignUpForm,
            "clean_username",
            lambda form: form.cleaned_data["username"],
        ):
            response = self.client.post(
                reverse("invitation_accept", kwargs={"token": token}),
                {
                    "username": "raced-invitee",
                    "password1": "Sensible-care-pass-42!",
                    "password2": "Sensible-care-pass-42!",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A user with that username already exists.")
        invitation.refresh_from_db()
        self.assertIsNone(invitation.consumed_at)
        self.assertEqual(
            Membership.objects.filter(household=self.household).count(),
            1,
        )
        self.assertEqual(
            User.objects.filter(username="raced-invitee").count(),
            1,
        )

    def test_membership_invitation_link_is_readonly_input_with_copy_controls(self):
        response = self.client.post(reverse("invitation_create"), follow=True)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('type="text" readonly value=', html)
        self.assertIn("data-copy-invite", html)
        self.assertIn('aria-live="polite"', html)
        self.assertIn('aria-labelledby="invite-link-title"', html)
        self.assertIn('id="invite-link-title"', html)
        self.assertNotRegex(html, r'<section class="invite-link"[^>]*role="status"')
        self.assertRegex(
            html,
            r'<p class="copy-status" role="status" aria-live="polite" data-copy-status>',
        )
        self.assertNotRegex(html, r'<section class="invite-link"[^>]*>.*<a href="http')

        other = User.objects.create_user(
            username="remove-button-member",
            password="Remove-pass-42!",
        )
        Membership.objects.create(user=other, household=self.household)
        members = self.client.get(reverse("household_members"))
        self.assertContains(members, 'aria-label="Remove remove-button-member"')
        self.assertRegex(
            members.content.decode(),
            r'<button class="button button-quiet button-danger" type="submit" '
            r'aria-label="Remove remove-button-member">Remove</button>',
        )

    def test_completion_forms_hide_duplicate_primary_add_task_cta(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=timezone.localdate(),
        )
        create = self.client.get(reverse("completion_create", args=[self.task.pk]))
        edit = self.client.get(
            reverse("completion_edit", args=[self.task.pk, completion.pk])
        )
        self.assertNotContains(create, "+ Add task")
        self.assertNotContains(edit, "+ Add task")
        detail = self.client.get(reverse("task_detail", args=[self.task.pk]))
        self.assertNotContains(detail, "+ Add task")
        calendar = self.client.get(reverse("calendar"))
        calendar_html = calendar.content.decode()
        self.assertNotIn("+ Add task", calendar_html)
        self.assertNotIn("nav-add-task", calendar_html)
        header = calendar_html.split('class="page-context-header"', 1)[1].split(
            "</section>", 1
        )[0]
        self.assertIn(">Add a task</a>", header)

    def test_read_only_views_reject_post_and_signup_rejects_other_methods(self):
        self.task.archived_at = timezone.now()
        self.task.save(update_fields=("archived_at",))
        for name, kwargs in (
            ("household_members", {}),
            ("settings", {}),
            ("archived_tasks", {}),
            ("task_detail", {"task_id": self.task.pk}),
            ("schedule", {}),
            ("calendar", {}),
        ):
            with self.subTest(view=name):
                response = self.client.post(reverse(name, kwargs=kwargs))
                self.assertEqual(response.status_code, 405)
        self.task.refresh_from_db()
        self.assertIsNotNone(self.task.archived_at)

        self.client.logout()
        for method in (self.client.put, self.client.delete):
            response = method(reverse("signup"))
            self.assertEqual(response.status_code, 405)

    def test_archived_empty_state_and_no_household_manifest_markup(self):
        response = self.client.get(reverse("archived_tasks"))
        self.assertContains(response, 'aria-labelledby="empty-archive-title"')
        self.assertContains(response, 'id="empty-archive-title"')

        memberless = User.objects.create_user(
            username="no-household-manifest-user",
            password="No-household-pass-42!",
        )
        self.client.force_login(memberless)
        response = self.client.get(reverse("schedule"))
        self.assertEqual(response.status_code, 403)
        self.assertContains(
            response,
            'rel="manifest"',
            status_code=403,
        )

    def test_offline_page_has_status_region_and_client_feedback_hooks(self):
        response = self.client.get(reverse("offline"))
        html = response.content.decode()
        self.assertIn('data-offline-status', html)
        self.assertIn('aria-live="polite"', html)

        static_dir = Path(__file__).resolve().parents[2] / "static" / "households"
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")
        self.assertIn("form-errors[role=\"alert\"], .form-errors", app_js)
        self.assertIn("data-offline-status", app_js)
        self.assertIn("Still offline. Reconnect and try again.", app_js)
        self.assertIn('window.matchMedia("(max-width: 60em)")', app_js)
        self.assertIn('document.querySelector(".messages")', app_js)
        app_css = (static_dir / "app.css").read_text(encoding="utf-8")
        self.assertNotIn("--panel-radius", app_css)
        self.assertIn('[tabindex]:not([tabindex="-1"]):focus-visible', app_css)
        self.assertIn('[tabindex="-1"]:focus-visible { outline: none; }', app_css)
        self.assertIn("overflow-wrap: anywhere", app_css)
        self.assertIn("minmax(min(13rem, 100%), 1fr)", app_css)
        self.assertIn(".auth-switch a { white-space: nowrap; }", app_css)
        self.assertIn(".revision-history > summary:hover", app_css)
        self.assertIn(".calendar-filters > summary:hover", app_css)
        for breakpoint in ("60em", "42.5em", "26.25em", "22.5em"):
            self.assertIn(f"@media (max-width: {breakpoint})", app_css)
        for old_breakpoint in ("960px", "680px", "420px", "360px"):
            self.assertNotIn(f"@media (max-width: {old_breakpoint})", app_css)
        self.assertIn("flex-wrap: wrap", app_css)
        self.assertIn(".page-heading > div:not(.task-actions) { min-width: 0; flex: 1 1 16rem; }", app_css)
        self.assertIn(".history-card-main { min-width: 0; flex: 1 1 14rem; }", app_css)
        self.assertIn("container-type: inline-size;", app_css)
        self.assertIn("@container (max-width: 60rem)", app_css)
        self.assertIn("@container (max-width: 52rem)", app_css)
        self.assertIn("@container (max-width: 42.5rem)", app_css)
        self.assertIn("env(safe-area-inset-left)", app_css)
        self.assertIn("overflow-wrap: anywhere", app_css)
        self.assertIn(".eyebrow {", app_css)
        self.assertRegex(app_css, r"\.eyebrow \{[^}]*overflow-wrap: anywhere;")
        self.assertRegex(app_css, r"\.message \{[^}]*overflow-wrap: anywhere;")

    def test_invalid_login_renders_focusable_error_summary(self):
        self.client.logout()
        response = self.client.post(
            reverse("login"),
            {
                "username": "form-member",
                "password": "Wrong-pass-42!",
            },
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(
            'class="form-errors form-errors-summary" role="alert" tabindex="-1" '
            'id="form-non-field-errors"',
            html,
        )

    def test_task_category_resolve_retries_after_concurrent_integrity_error(self):
        existing = TaskCategory.objects.create(
            household=self.household,
            label="Dogs",
        )
        real_filter = TaskCategory.objects.filter
        calls = {"count": 0}

        def racing_filter(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                return TaskCategory.objects.none()
            return real_filter(*args, **kwargs)

        with patch.object(
            TaskCategory.objects,
            "filter",
            side_effect=racing_filter,
        ):
            resolved = TaskCategory.resolve(self.household, "dogs", None)
        self.assertEqual(resolved.pk, existing.pk)
        self.assertEqual(
            TaskCategory.objects.filter(household=self.household).count(),
            1,
        )

    def test_task_form_metadata_attrs(self):
        form = TaskForm(household=self.household)
        self.assertEqual(form.fields["name"].widget.attrs["autocomplete"], "off")
        self.assertEqual(
            form.fields["target_interval_days"].widget.attrs["inputmode"],
            "numeric",
        )


def _contrast_ratio(foreground, background):
    def luminance(hex_color):
        value = hex_color.lstrip("#")
        channels = [int(value[index:index + 2], 16) / 255 for index in (0, 2, 4)]
        linear = [
            channel / 12.92
            if channel <= 0.04045
            else ((channel + 0.055) / 1.055) ** 2.4
            for channel in channels
        ]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    lighter, darker = sorted(
        (luminance(foreground), luminance(background)), reverse=True
    )
    return (lighter + 0.05) / (darker + 0.05)


class CalendarEncodingAndContextTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="calendar-encoding-user",
            password="Calendar-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.today = timezone.localdate()
        self.first_day = self.today.replace(day=1)
        self.client.force_login(self.user)

    def test_legend_icons_accessible_names_and_archived_marker_inside_entry(self):
        active = Task.objects.create(
            household=self.household,
            name="Plant care",
            target_interval_days=1,
        )
        Completion.objects.create(task=active, completed_on=self.first_day)
        archived = Task.objects.create(
            household=self.household,
            name="Bedding wash",
            archived_at=timezone.now(),
        )
        Completion.objects.create(task=archived, completed_on=self.first_day.replace(day=2))

        month = self.first_day.strftime("%Y-%m")
        response = self.client.get(reverse("calendar"), {"month": month})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["has_archived_entries"])
        self.assertTrue(response.context["has_any_tasks"])
        html = response.content.decode()
        self.assertIn('class="calendar-legend"', html)
        self.assertIn("Suggested (estimate)", html)
        self.assertIn("Scheduled", html)
        self.assertIn("calendar-legend-chip is-completed", html)
        self.assertIn("calendar-legend-chip is-scheduled", html)
        self.assertIn("calendar-legend-chip is-suggested", html)
        self.assertIn("calendar-legend-chip is-archived", html)
        self.assertIn("icon-check", html)
        self.assertIn("icon-calendar", html)
        self.assertIn("icon-clock", html)
        self.assertIn("icon-archive", html)
        self.assertIn('aria-hidden="true"', html)
        self.assertIn(
            '<span class="visually-hidden">Completed: </span>',
            html,
        )
        self.assertIn(
            '<span class="visually-hidden">Suggested estimate: </span>',
            html,
        )
        self.assertNotIn("calendar-entry-kind", html)
        self.assertRegex(
            html,
            r'(?s)<li class="calendar-entry is-completed is-archived">.*?<a class="calendar-entry-link"[^>]*>.*?Archived.*?</a>.*?</li>',
        )
        self.assertRegex(
            html,
            r'(?s)<li class="calendar-entry is-suggested">.*?calendar-entry-link',
        )

    def test_today_marker_and_mobile_agenda_today_cue(self):
        task = Task.objects.create(household=self.household, name="Today care")
        Completion.objects.create(task=task, completed_on=self.today)
        response = self.client.get(reverse("calendar"))
        html = response.content.decode()
        self.assertIn(
            f'<time class="calendar-date" datetime="{self.today.isoformat()}" aria-current="date">{self.today.day}</time>',
            html,
        )
        self.assertRegex(
            html,
            r'<h3 aria-current="date"><time datetime="'
            + re.escape(self.today.isoformat())
            + r'">.*?</time> <span class="today-cue">Today</span></h3>',
        )

    def test_current_month_link_only_when_not_viewing_current_month(self):
        Task.objects.create(household=self.household, name="Some task")
        current_response = self.client.get(reverse("calendar"))
        self.assertIsNone(current_response.context["current_month_url"])
        self.assertNotContains(current_response, "Current month")
        previous_month = (self.first_day - timedelta(days=1)).replace(day=1)
        response = self.client.get(
            reverse("calendar"),
            {"month": previous_month.strftime("%Y-%m")},
        )
        self.assertEqual(
            response.context["current_month_url"],
            f"?month={self.first_day.strftime('%Y-%m')}",
        )
        self.assertContains(response, "Current month")
        self.assertContains(
            response,
            f'href="?month={self.first_day.strftime("%Y-%m")}"',
        )

    def test_subcategory_filter_marks_parent_ancestor_and_archived_sidebar_task(self):
        root = TaskCategory.resolve(self.household, "Dogs", None)
        subcategory = TaskCategory.resolve(self.household, "Dogs", "Bath")
        self.task = Task.objects.create(
            household=self.household,
            name="Maki bath",
            category=subcategory,
        )
        archived = Task.objects.create(
            household=self.household,
            name="Old task",
            category=subcategory,
            archived_at=timezone.now(),
        )
        response = self.client.get(
            reverse("calendar"),
            {"category": root.pk, "subcategory": subcategory.pk},
        )
        root_link = next(
            link for link in response.context["category_links"] if link["label"] == "Dogs"
        )
        self.assertFalse(root_link["selected"])
        self.assertTrue(root_link["ancestor"])
        html = response.content.decode()
        self.assertIn(
            f'href="?month={self.today.strftime("%Y-%m")}&amp;category={root.pk}" class="is-ancestor" data-ancestor="true"',
            html,
        )
        self.assertEqual(html.count('aria-current="true"'), 1)
        archived_link = next(
            link for link in response.context["task_links"] if link["label"] == "Old task"
        )
        self.assertTrue(archived_link["archived"])
        self.assertIn(
            f'<li class="is-archived"><a href="?month={self.today.strftime("%Y-%m")}&amp;task={archived.pk}">Old task</a><span class="tag tag-archived">Archived</span></li>',
            html,
        )

    def test_zero_task_calendar_empty_state_and_archived_only_visibility(self):
        response = self.client.get(reverse("calendar"))
        self.assertFalse(response.context["has_any_tasks"])
        html = response.content.decode()
        self.assertIn('class="empty-state calendar-empty-state"', html)
        self.assertIn("No active tasks yet.", html)
        self.assertIn(f'href="{reverse("task_create")}">Add a task</a>', html)
        self.assertNotIn("+ Add task", html)
        context_header = html.split('class="page-context-header"', 1)[1].split(
            "</section>", 1
        )[0]
        self.assertNotIn("Add a task</a>", context_header)
        self.assertIn("Completed, scheduled, and suggested dates.", context_header)
        self.assertNotIn("estimates, not deadlines", context_header)
        self.assertNotIn("calendar-grid-wrap", html)
        self.assertNotIn("Clear filter", html)

        archived = Task.objects.create(
            household=self.household,
            name="Archived care",
            archived_at=timezone.now(),
        )
        Completion.objects.create(task=archived, completed_on=self.today)
        archived_response = self.client.get(reverse("calendar"))
        self.assertTrue(archived_response.context["has_any_tasks"])
        archived_html = archived_response.content.decode()
        self.assertIn("calendar-grid", archived_html)
        self.assertIn("Archived care", archived_html)
        self.assertIn("calendar-entry is-completed is-archived", archived_html)
        self.assertIn("calendar-legend-chip is-archived", archived_html)
        self.assertNotIn("+ Add task", archived_html)
        self.assertIn("calendar-filters", archived_html)
        archived_header = archived_html.split(
            'class="page-context-header"', 1
        )[1].split("</section>", 1)[0]
        self.assertIn(">Add a task</a>", archived_header)
        self.assertEqual(
            archived_html.count(
                "Suggested dates are estimates, not deadlines."
            ),
            1,
        )
        self.assertNotIn(
            "Recorded next dates and target-interval suggestions (estimates, not deadlines).",
            archived_html,
        )


class ScheduleAndDetailContextTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="schedule-action-user",
            password="Schedule-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.task = Task.objects.create(
            household=self.household,
            name="Maki bath",
            target_interval_days=7,
        )
        self.today = timezone.localdate()
        self.client.force_login(self.user)

    def test_empty_schedule_primary_cta_inside_empty_card_and_archived_link_hidden(self):
        self.task.delete()
        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertIn("<title>Care tasks · HomeCycle</title>", html)
        self.assertIn('<h1 id="home-title" class="visually-hidden">Care tasks</h1>', html)
        self.assertIn(
            f'<p class="context-title"><time datetime="{self.today.isoformat()}">',
            html,
        )
        self.assertNotIn("context-summary", html)
        self.assertNotIn("Suggested dates are estimates, not deadlines.", html)
        self.assertIn("No care tasks yet", html)
        self.assertIn('<a href="/" aria-current="page">Care tasks</a>', html)
        self.assertNotIn("Your household", html)
        empty_index = html.index('class="empty-state"')
        add_index = html.index("Add your first task")
        self.assertGreater(add_index, empty_index)
        self.assertNotIn("Archived tasks", html)
        self.assertNotIn("+ Add task", html)

        archived = Task.objects.create(
            household=self.household,
            name="Old task",
            archived_at=timezone.now(),
        )
        response = self.client.get(reverse("schedule"))
        self.assertContains(response, reverse("archived_tasks"))
        self.assertContains(response, "Archived tasks")
        self.assertContains(response, "Add your first task")

    def test_quick_log_success_message_names_task(self):
        response = self.client.post(
            reverse("completion_create", args=[self.task.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "log_today": "1",
                "next": "/",
            },
            follow=True,
        )
        self.assertContains(response, "Completion recorded for Maki bath.")
        self.assertContains(response, "Done today")
        card = response.content.decode().split('class="task-card is-done-today"', 1)[1]
        self.assertNotIn("button-primary", card.split('class="task-actions"', 1)[1].split("</article>", 1)[0])

    def test_task_card_title_links_to_detail_and_archive_lives_on_detail(self):
        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertIn(
            f'<h3 id="task-title-{self.task.pk}" class="task-card-title"><a href="{reverse("task_detail", args=[self.task.pk])}?next=/">Maki bath</a></h3>',
            html,
        )
        self.assertNotContains(response, "Archive task")
        self.assertNotContains(response, "Edit task")
        Completion.objects.create(task=self.task, completed_on=self.today)
        detail = self.client.get(reverse("task_detail", args=[self.task.pk]))
        detail_html = detail.content.decode()
        self.assertIn('class="stat-value task-interval"', detail_html)
        self.assertIn('class="stat-value task-suggestion"', detail_html)
        self.assertIn(f'action="{reverse("task_archive", args=[self.task.pk])}"', detail_html)
        self.assertIn('<details class="archive-confirm">', detail_html)
        self.assertIn("Confirm archive", detail_html)
        self.assertIn("button-quiet button-danger", detail_html)

    def test_completion_history_uses_visible_heading_aria_labelledby(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
        )
        response = self.client.get(reverse("task_detail", args=[self.task.pk]))
        html = response.content.decode()
        self.assertIn(
            f'<article class="history-card" aria-labelledby="completion-title-{completion.pk}">',
            html,
        )
        self.assertNotIn('aria-label="Completion ', html)
        self.assertIn(
            f'<h3 id="completion-title-{completion.pk}" class="history-row-title">',
            html,
        )
        self.assertIn(f'<time datetime="{self.today.isoformat()}">', html)
        self.assertNotIn("Completion <time", html)
        self.assertIn("Recorded by schedule-action-user", html)

    def test_undone_badge_uses_flex_change_wrapper(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
        )
        older = self.today - timedelta(days=2)
        self.client.post(
            reverse("completion_edit", args=[self.task.pk, completion.pk]),
            {"completed_on": older.isoformat(), "attributed_to": ""},
        )
        revision = CompletionRevision.objects.get(completion=completion)
        self.client.post(
            reverse("completion_undo", args=[self.task.pk, completion.pk, revision.pk])
        )
        response = self.client.get(reverse("task_detail", args=[self.task.pk]))
        html = response.content.decode()
        self.assertIn('<span class="revision-change-text">', html)
        self.assertIn('<span class="badge revision-undone">Undone</span>', html)

    def test_header_add_task_only_on_calendar(self):
        self.task.archived_at = timezone.now()
        self.task.save(update_fields=("archived_at",))
        for name, kwargs in (
            ("schedule", {}),
            ("task_detail", {"task_id": self.task.pk}),
            ("archived_tasks", {}),
            ("household_members", {}),
            ("task_create", {}),
            ("calendar", {}),
        ):
            with self.subTest(route=name):
                response = self.client.get(reverse(name, kwargs=kwargs))
                html = response.content.decode()
                self.assertNotIn("+ Add task", html)
                self.assertNotIn("nav-add-task", html)
        calendar = self.client.get(reverse("calendar")).content.decode()
        header = calendar.split('class="page-context-header"', 1)[1].split(
            "</section>", 1
        )[0]
        self.assertIn(">Add a task</a>", header)
        self.assertNotIn(">Add a task</a>", calendar.split("</section>", 1)[1])

    def test_archived_list_shows_last_done_and_muted_card(self):
        Completion.objects.create(task=self.task, completed_on=self.today)
        self.client.post(reverse("task_archive", args=[self.task.pk]))
        response = self.client.get(reverse("archived_tasks"))
        html = response.content.decode()
        self.assertIn('class="task-card is-archived"', html)
        self.assertIn('<span class="tag tag-archived">Archived</span>', html)
        self.assertIn("Last done", html)
        self.assertIn(self.today.strftime("%b %-d, %Y"), html)


class MembersAndInvitationContextTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="members-context-user",
            password="Members-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.client.force_login(self.user)
        self.now = timezone.now()

    def _invitation(self, token, **overrides):
        values = {
            "household": self.household,
            "created_by": self.user,
            "token_digest": hashlib.sha256(token.encode()).hexdigest(),
            "expires_at": self.now + timedelta(days=7),
        }
        values.update(overrides)
        return Invitation.objects.create(**values)

    def test_invitation_status_pills_dates_creator_and_unique_revoke_label(self):
        active = self._invitation("active-token")
        used = self._invitation(
            "used-token",
            consumed_at=self.now - timedelta(hours=2),
        )
        expired = self._invitation(
            "expired-token",
            expires_at=self.now - timedelta(hours=1),
        )
        revoked = self._invitation(
            "revoked-token",
            revoked_at=self.now - timedelta(hours=3),
        )
        response = self.client.get(reverse("household_members"))
        html = response.content.decode()
        for key, label in (
            ("active", "Active"),
            ("used", "Used"),
            ("expired", "Expired"),
            ("revoked", "Revoked"),
        ):
            self.assertIn(f'class="status-pill status-{key}">{label}</span>', html)
        self.assertIn("Expires <time", html)
        self.assertIn("Used <time", html)
        self.assertIn("Expired <time", html)
        self.assertIn("Revoked <time", html)
        self.assertIn("Created by members-context-user", html)
        self.assertIn(
            f'aria-label="Revoke invitation created {active.created_at.strftime("%b %-d, %Y")}',
            html,
        )
        self.assertIn("expiring", html)
        self.assertNotIn(
            reverse("invitation_revoke", args=[used.pk]),
            html,
        )
        self.assertNotIn(
            reverse("invitation_revoke", args=[expired.pk]),
            html,
        )
        self.assertNotIn(
            reverse("invitation_revoke", args=[revoked.pk]),
            html,
        )

    def test_invitation_accept_uses_auth_card_and_signed_in_context(self):
        token = "context-token"
        Invitation.objects.create(
            household=self.household,
            created_by=self.user,
            token_digest=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=self.now + timedelta(days=7),
        )
        memberless = User.objects.create_user(
            username="signed-in-memberless",
            password="Memberless-pass-42!",
        )
        self.client.force_login(memberless)
        path = reverse("invitation_accept", kwargs={"token": token})
        authenticated = self.client.get(path)
        html = authenticated.content.decode()
        self.assertIn('class="auth-card"', html)
        self.assertIn("Signed in as", html)
        self.assertIn("signed-in-memberless", html)
        self.assertNotIn("private-nav", html)
        self.client.logout()
        anonymous = self.client.get(path)
        self.assertIn('class="auth-card"', anonymous.content.decode())

    def test_already_member_invitation_unavailable_keeps_single_header_sign_out(self):
        token = "already-member-token"
        Invitation.objects.create(
            household=self.household,
            created_by=self.user,
            token_digest=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=self.now + timedelta(days=7),
        )
        response = self.client.get(
            reverse("invitation_accept", kwargs={"token": token})
        )
        self.assertEqual(response.status_code, 410)
        html = response.content.decode()
        self.assertEqual(html.count(f'action="{reverse("logout")}"'), 1)
        self.assertIn("Back to care tasks", html)
        self.assertNotIn("Back to tasks", html)
        self.assertNotIn("+ Add task", html)
        self.assertIn("status-state", html)


class FormPolishAndStatusPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="form-polish-user",
            password="Form-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.task = Task.objects.create(household=self.household, name="Care")
        self.client.force_login(self.user)

    def test_field_error_before_help_and_required_markers(self):
        response = self.client.post(
            reverse("task_create"),
            {
                "name": "Walk dog",
                "target_interval_days": "",
                "category_label": "",
                "subcategory_label": "Morning",
            },
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('class="required-mark">Required</span>', html)
        self.assertLess(
            html.index('id="id_subcategory_label_error"'),
            html.index('id="id_subcategory_label_helptext"'),
        )
        self.assertIn('<p class="field-error-text">Choose a category before adding a subcategory.</p>', html)
        self.assertIn('id="id_category_label_helptext"', html)
        self.assertNotIn(
            '<ul class="errorlist">\n<li>Choose a category',
            html,
        )
        completion_form = self.client.get(
            reverse("completion_create", args=[self.task.pk])
        )
        self.assertContains(completion_form, 'class="required-mark">Required</span>')
        self.assertContains(completion_form, "Recorded by")
        self.assertContains(completion_form, "No member attributed")

    def test_form_error_summary_and_invalid_focus_css(self):
        self.client.logout()
        response = self.client.post(
            reverse("login"),
            {"username": "form-polish-user", "password": "Wrong-pass-42!"},
        )
        html = response.content.decode()
        self.assertIn('class="form-errors form-errors-summary"', html)
        self.assertIn('id="form-non-field-errors"', html)
        self.assertIn("tabindex=\"-1\"", html)
        css = (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "app.css"
        ).read_text(encoding="utf-8")
        self.assertIn(".form-errors-summary {", css)
        self.assertIn("background: var(--danger-wash);", css)
        self.assertIn("outline-color: var(--danger);", css)

    def test_status_pages_have_svg_icons_and_accessible_markup(self):
        offline = self.client.get(reverse("offline"))
        offline_html = offline.content.decode()
        self.assertIn('<svg class="icon icon-offline"', offline_html)
        self.assertIn('class="skip-link"', offline_html)
        self.assertIn('class="site-header"', offline_html)
        self.assertIn('role="status" aria-live="polite"', offline_html)
        for old_glyph in ("✦", "⌂", "✺"):
            self.assertNotIn(old_glyph, offline_html)

        memberless = User.objects.create_user(
            username="status-no-household",
            password="Status-pass-42!",
        )
        self.client.force_login(memberless)
        no_household = self.client.get(reverse("schedule"))
        no_household_html = no_household.content.decode()
        self.assertEqual(no_household.status_code, 403)
        self.assertIn('<svg class="icon icon-home"', no_household_html)
        self.assertIn("status-state", no_household_html)
        self.assertIn("no-household-state", no_household_html)
        self.assertNotIn("⌂", no_household_html)

        self.client.force_login(self.user)
        unavailable = self.client.get(
            reverse("invitation_accept", kwargs={"token": "missing"})
        )
        unavailable_html = unavailable.content.decode()
        self.assertIn('<svg class="icon icon-link-off"', unavailable_html)
        self.assertIn("status-state", unavailable_html)


class TokenContrastAndCssGuardTests(TestCase):
    def _css(self):
        return (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "app.css"
        ).read_text(encoding="utf-8")

    def _token(self, css, name):
        match = re.search(rf"{re.escape(name)}:\s*(#[0-9a-fA-F]{{6}});", css)
        self.assertIsNotNone(match, name)
        return match.group(1)

    def _rule(self, css, selector):
        match = re.search(
            rf"{re.escape(selector)}\s*\{{([^}}]*)\}}",
            css,
            re.S,
        )
        self.assertIsNotNone(match, selector)
        return match.group(1)

    def _hex_rule(self, css, name):
        match = re.search(rf"{re.escape(name)}:\s*(#[0-9a-fA-F]{{6}});", css)
        self.assertIsNotNone(match, name)
        return match.group(1)

    def test_exhaustive_token_contrast_matrix(self):
        css = self._css()
        token = lambda name: self._hex_rule(css, name)

        def ratio(fg_token, bg_token):
            return _contrast_ratio(token(fg_token), token(bg_token))

        text_pairs = [
            ("--color-ink-900", "--color-white"),
            ("--color-ink-900", "--color-bone-100"),
            ("--color-ink-900", "--color-bone-200"),
            ("--color-ink-900", "--color-bone-300"),
            ("--color-ink-900", "--color-forest-wash"),
            ("--color-ink-900", "--color-amber-wash"),
            ("--color-ink-900", "--color-row-hover"),
            ("--color-ink-600", "--color-white"),
            ("--color-ink-600", "--color-bone-100"),
            ("--color-ink-600", "--color-bone-200"),
            ("--color-ink-600", "--color-bone-300"),
            ("--color-ink-600", "--color-forest-wash"),
            ("--color-ink-600", "--color-amber-wash"),
            ("--color-ink-600", "--color-row-hover"),
            ("--color-white", "--color-forest-700"),
            ("--color-white", "--color-forest-800"),
            ("--color-forest-700", "--color-white"),
            ("--color-forest-700", "--color-bone-100"),
            ("--color-forest-800", "--color-white"),
            ("--color-forest-800", "--color-bone-100"),
            ("--color-forest-800", "--color-bone-300"),
            ("--color-forest-800", "--color-forest-wash"),
            ("--color-amber-800", "--color-amber-wash"),
            ("--color-amber-800", "--color-white"),
            ("--color-white", "--color-danger-700"),
            ("--color-white", "--color-danger-800"),
            ("--color-danger-700", "--color-white"),
            ("--color-danger-700", "--color-danger-wash"),
            ("--color-danger-700", "--color-bone-100"),
        ]
        for fg, bg in text_pairs:
            with self.subTest(foreground=fg, background=bg):
                self.assertGreaterEqual(ratio(fg, bg), 4.5)

        ui_pairs = [
            ("--color-amber-700", "--color-white"),
            ("--color-amber-700", "--color-amber-wash"),
            ("--color-line-strong", "--color-white"),
            ("--color-line-strong", "--color-bone-100"),
            ("--color-line-strong", "--color-bone-200"),
            ("--color-forest-700", "--color-white"),
            ("--color-forest-700", "--color-bone-100"),
            ("--color-forest-700", "--color-bone-200"),
            ("--color-forest-700", "--color-forest-wash"),
            ("--color-danger-700", "--color-white"),
            ("--color-danger-700", "--color-danger-wash"),
        ]
        for fg, bg in ui_pairs:
            with self.subTest(ui_foreground=fg, ui_background=bg):
                self.assertGreaterEqual(ratio(fg, bg), 3.0)

        self.assertEqual(token("--color-ink-600"), "#53625b")
        self.assertEqual(token("--color-ink-900"), "#1d2a25")
        self.assertEqual(token("--color-bone-100"), "#f5f4ef")
        self.assertEqual(token("--color-bone-200"), "#efede6")
        self.assertEqual(token("--color-white"), "#ffffff")
        self.assertEqual(token("--color-forest-700"), "#28634f")
        self.assertEqual(token("--color-forest-800"), "#1f4f3f")
        self.assertEqual(token("--color-forest-wash"), "#ebf3ef")
        self.assertEqual(token("--color-amber-800"), "#4a3510")
        self.assertEqual(token("--color-amber-700"), "#7d5a1c")
        self.assertEqual(token("--color-amber-wash"), "#f5eedc")
        self.assertEqual(token("--color-danger-700"), "#9b3831")
        self.assertEqual(token("--color-danger-800"), "#7c2a24")
        self.assertEqual(token("--color-danger-wash"), "#f8ebe9")
        self.assertEqual(token("--color-line-strong"), "#737f78")

    def test_dark_mode_token_contrast_matrix(self):
        css = self._css()
        token = lambda name: self._hex_rule(css, name)

        def ratio(fg_token, bg_token):
            return _contrast_ratio(token(fg_token), token(bg_token))

        dark_text_pairs = [
            ("--color-night-ink-100", "--color-night-900"),
            ("--color-night-ink-100", "--color-night-950"),
            ("--color-night-ink-100", "--color-night-850"),
            ("--color-night-ink-100", "--color-night-875"),
            ("--color-night-ink-100", "--color-night-800"),
            ("--color-night-ink-100", "--color-forest-wash-dark"),
            ("--color-night-ink-100", "--color-amber-wash-dark"),
            ("--color-night-ink-100", "--color-danger-wash-dark"),
            ("--color-night-ink-300", "--color-night-900"),
            ("--color-night-ink-300", "--color-night-950"),
            ("--color-night-ink-300", "--color-night-850"),
            ("--color-night-ink-300", "--color-night-875"),
            ("--color-night-ink-300", "--color-night-800"),
            ("--color-night-ink-300", "--color-forest-wash-dark"),
            ("--color-night-ink-300", "--color-amber-wash-dark"),
            ("--color-night-ink-300", "--color-danger-wash-dark"),
            ("--color-forest-950", "--color-forest-400"),
            ("--color-forest-950", "--color-forest-300"),
            ("--color-night-950", "--color-night-ink-100"),
            ("--color-forest-400", "--color-night-900"),
            ("--color-forest-400", "--color-night-950"),
            ("--color-forest-400", "--color-night-850"),
            ("--color-forest-300", "--color-night-900"),
            ("--color-forest-300", "--color-night-950"),
            ("--color-forest-300", "--color-night-850"),
            ("--color-forest-300", "--color-night-800"),
            ("--color-forest-300", "--color-forest-wash-dark"),
            ("--color-amber-300", "--color-amber-wash-dark"),
            ("--color-amber-300", "--color-night-900"),
            ("--color-amber-300", "--color-night-950"),
            ("--color-amber-300", "--color-night-850"),
            ("--color-danger-950", "--color-danger-400"),
            ("--color-danger-950", "--color-danger-300"),
            ("--color-danger-400", "--color-night-900"),
            ("--color-danger-400", "--color-night-950"),
            ("--color-danger-400", "--color-danger-wash-dark"),
            ("--color-danger-400", "--color-night-850"),
        ]
        for fg, bg in dark_text_pairs:
            with self.subTest(dark_foreground=fg, dark_background=bg):
                self.assertGreaterEqual(ratio(fg, bg), 4.5)

        dark_ui_pairs = [
            ("--color-night-line-strong", "--color-night-900"),
            ("--color-night-line-strong", "--color-night-950"),
            ("--color-night-line-strong", "--color-night-850"),
            ("--color-night-dashed-line", "--color-night-900"),
            ("--color-forest-400", "--color-night-900"),
            ("--color-forest-400", "--color-night-950"),
            ("--color-forest-400", "--color-night-850"),
            ("--color-forest-400", "--color-forest-wash-dark"),
            ("--color-amber-400", "--color-night-900"),
            ("--color-amber-400", "--color-amber-wash-dark"),
            ("--color-amber-400", "--color-night-950"),
            ("--color-danger-400", "--color-night-900"),
            ("--color-danger-400", "--color-danger-wash-dark"),
            ("--color-danger-400", "--color-night-950"),
        ]
        for fg, bg in dark_ui_pairs:
            with self.subTest(dark_ui_foreground=fg, dark_ui_background=bg):
                self.assertGreaterEqual(ratio(fg, bg), 3.0)

        expected_dark_primitives = {
            "--color-night-950": "#121816",
            "--color-night-900": "#19211e",
            "--color-night-875": "#202b27",
            "--color-night-850": "#1f2a26",
            "--color-night-800": "#273530",
            "--color-night-line": "#2e3c36",
            "--color-night-line-soft": "#24302b",
            "--color-night-line-strong": "#73867e",
            "--color-night-dashed-line": "#657870",
            "--color-night-ink-100": "#eceae3",
            "--color-night-ink-300": "#a3b2ab",
            "--color-forest-400": "#55a888",
            "--color-forest-300": "#6ec0a0",
            "--color-forest-950": "#0f1915",
            "--color-forest-wash-dark": "#1a2f27",
            "--color-amber-300": "#e4be7a",
            "--color-amber-400": "#c49341",
            "--color-amber-wash-dark": "#2c2315",
            "--color-danger-400": "#e28279",
            "--color-danger-300": "#ec9b93",
            "--color-danger-950": "#210c0a",
            "--color-danger-wash-dark": "#331c1a",
        }
        for name, value in expected_dark_primitives.items():
            with self.subTest(dark_token=name):
                self.assertEqual(token(name), value)

    def test_dark_theme_blocks_semantic_remap_and_color_guards(self):
        css = self._css()
        dark_match = re.search(
            r':root\[data-theme="dark"\]\s*\{([^}]*)\}', css, re.S
        )
        self.assertIsNotNone(dark_match)
        media_match = re.search(
            r"@media \(prefers-color-scheme: dark\)\s*\{\s*"
            r':root:not\(\[data-theme="light"\]\)\s*\{([^}]*)\}',
            css,
            re.S,
        )
        self.assertIsNotNone(media_match)
        self.assertIn("color-scheme: light;", css)

        dark_mapping = {
            "--ink": "--color-night-ink-100",
            "--ink-muted": "--color-night-ink-300",
            "--canvas": "--color-night-950",
            "--paper": "--color-night-900",
            "--surface-subtle": "--color-night-850",
            "--hover-wash": "--color-night-800",
            "--row-hover": "--color-night-875",
            "--line": "--color-night-line",
            "--line-soft": "--color-night-line-soft",
            "--line-strong": "--color-night-line-strong",
            "--dashed-line": "--color-night-dashed-line",
            "--green": "--color-forest-400",
            "--green-dark": "--color-forest-300",
            "--forest-wash": "--color-forest-wash-dark",
            "--scheduled-ink": "--color-amber-300",
            "--scheduled-border": "--color-amber-400",
            "--scheduled-wash": "--color-amber-wash-dark",
            "--danger": "--color-danger-400",
            "--danger-dark": "--color-danger-300",
            "--danger-wash": "--color-danger-wash-dark",
            "--focus-ring": "--color-forest-400",
            "--on-primary": "--color-forest-950",
            "--on-danger": "--color-danger-950",
            "--on-ink": "--color-night-950",
            "--brand-mark-bg": "--green",
            "--brand-mark-fg": "--on-primary",
        }
        for label, block in (
            ("data-theme", dark_match.group(1)),
            ("prefers-color-scheme", media_match.group(1)),
        ):
            with self.subTest(block=label):
                self.assertIn("color-scheme: dark;", block)
                for semantic, primitive in dark_mapping.items():
                    self.assertIn(f"{semantic}: var({primitive});", block)
                self.assertIn(
                    "--shadow-subtle: 0 1px 2px rgb(0 0 0 / 0.28);", block
                )
                self.assertIn(
                    "--shadow-card: 0 8px 24px rgb(0 0 0 / 0.36);", block
                )

        root_match = re.search(r":root\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(root_match)
        for token_line in (
            "--on-primary: var(--color-white);",
            "--on-danger: var(--color-white);",
            "--on-ink: var(--color-white);",
            "--brand-mark-bg: var(--green);",
            "--brand-mark-fg: var(--on-primary);",
        ):
            self.assertIn(token_line, root_match.group(1))

        outside_root = css[: root_match.start()] + css[root_match.end() :]
        self.assertIsNone(
            re.search(r"#[0-9a-fA-F]{3,8}\b", outside_root),
            "Hardcoded hex color outside :root primitive tokens",
        )
        self.assertNotIn("var(--white)", css)

        templates_dir = (
            Path(__file__).resolve().parents[1] / "templates" / "households"
        )
        for template in sorted(templates_dir.glob("*.html")):
            markup = template.read_text(encoding="utf-8").replace(
                '<meta name="theme-color" content="#f5f4ef">', ""
            )
            with self.subTest(template=template.name):
                self.assertIsNone(
                    re.search(r"#[0-9a-fA-F]{3,8}\b", markup), template.name
                )

        brand = (templates_dir / "_brand.html").read_text(encoding="utf-8")
        self.assertNotIn("#ffffff", brand)
        self.assertNotIn("style=", brand)
        for class_name in (
            "brand-mark-bg",
            "brand-mark-line",
            "brand-mark-dot",
            "brand-mark-ring",
        ):
            self.assertIn(class_name, brand)
        for rule in (
            ".brand-mark-bg { fill: var(--brand-mark-bg); }",
            ".brand-mark-line { stroke: var(--brand-mark-fg); stroke-opacity: 0.42; }",
            ".brand-mark-dot { fill: var(--brand-mark-fg); }",
            ".brand-mark-ring { fill: var(--brand-mark-bg); stroke: var(--brand-mark-fg); }",
        ):
            self.assertIn(rule, css)

        for rule in (
            ".field select option { background: var(--paper); color: var(--ink); }",
            ".radio-option-rich:has(input:checked) {\n    border-color: var(--green);\n    box-shadow: inset 3px 0 0 var(--green);\n    background: var(--forest-wash);\n}",
            ".radio-option-rich:has(input:focus-visible) {\n    outline: 3px solid var(--focus-ring);\n    outline-offset: 2px;\n}",
            ".empty-state > * { min-width: 0; max-width: 100%; }",
        ):
            self.assertIn(rule, css)
        self.assertIn("padding: clamp(1.1rem, 4.5vw, 2rem);", css)
        media_42_5 = css.split("@media (max-width: 42.5em)", 1)[1].split(
            "@media (max-width: 26.25em)", 1
        )[0]
        self.assertIn("gap: 0.25rem 0.75rem;", media_42_5)
        media_22_5 = css.split("@media (max-width: 22.5em)", 1)[1].split(
            "@media (prefers-reduced-motion: reduce)", 1
        )[0]
        self.assertIn(".mobile-nav { gap: 0.25rem 0.65rem; }", media_22_5)
        for selector in (
            ".settings-section",
            ".settings-intro",
            ".settings-status",
            ".settings-noscript",
            ".radio-option-copy",
            ".radio-option-title",
            ".radio-option-desc",
            ".radio-option-check",
        ):
            self.assertIn(selector, css)
        settings_status = self._rule(css, ".settings-status")
        self.assertIn("color: var(--ink-muted);", settings_status)

        nginx = (
            Path(__file__).resolve().parents[2]
            / "deploy"
            / "nginx"
            / "homecycle.conf.example"
        ).read_text(encoding="utf-8")
        csp_line = next(
            line for line in nginx.splitlines() if "Content-Security-Policy" in line
        )
        self.assertIn("script-src 'self';", csp_line)
        self.assertIn("style-src 'self';", csp_line)
        self.assertIn("font-src 'self';", csp_line)
        self.assertNotIn("unsafe-inline", csp_line)
        self.assertNotIn("unsafe-eval", csp_line)

    def test_rich_radio_check_visibility_and_narrow_container_guards(self):
        css = self._css()
        check_rule = self._rule(css, ".radio-option-check")
        self.assertIn("display: inline-flex;", check_rule)
        self.assertIn("visibility: hidden;", check_rule)
        self.assertNotIn("display: none;", check_rule)
        checked_rule = self._rule(
            css, ".radio-option-rich:has(input:checked) .radio-option-check"
        )
        self.assertIn("visibility: visible;", checked_rule)
        self.assertNotIn("display:", checked_rule)
        narrow = css.split("@container (max-width: 15rem)", 1)[1].split(
            "@media (any-pointer: coarse)", 1
        )[0]
        for snippet in (
            ".settings-section,",
            ".form-card { padding: 1rem clamp(0.5rem, 3vw, 1.4rem); }",
            "grid-template-columns: auto minmax(0, 1fr) auto;",
            "gap: 0.3rem 0.3rem;",
            "padding: 0.55rem 0.5rem;",
            ".radio-option-rich .radio-option-copy { display: contents; }",
            ".radio-option-rich .radio-option-title {",
            "grid-column: 2;",
            "font-size: 0.86rem;",
            ".radio-option-rich .radio-option-desc { grid-column: 1 / -1; grid-row: 2; }",
            '.field .radio-option-rich input[type="radio"] {',
            "grid-column: 1;",
            "width: 1rem;",
            ".radio-option-rich .radio-option-check { grid-column: 3; grid-row: 1; align-self: start; margin-top: 0.15em; }",
            ".rhythm-subpanel { margin-left: 0.35rem; padding: 0.5rem; }",
        ):
            with self.subTest(narrow_snippet=snippet):
                self.assertIn(snippet, narrow)

    def test_visual_refresh_token_and_breakpoint_guards(self):
        css = self._css()
        for retired in (
            "--color-paper",
            "--color-canvas",
            "--color-green-700",
            "--color-green-800",
            "--color-mint",
            "--color-lime",
            "--color-scheduled-wash",
            "--color-hover-wash",
            "--color-outside-month",
            "--color-card-accent",
            "--color-shadow",
            "--radius-lg",
            "--radius-xl",
            "--mint",
            "--lime",
            "--card-accent",
            "--outside-month",
            "--card-radius",
            ".nav-add-task",
            ".section-heading",
        ):
            with self.subTest(retired=retired):
                self.assertNotIn(retired, css)
        self.assertNotIn("--shadow:", css)
        self.assertIsNone(re.search(r"font-weight:\s*7\d\d", css))
        self.assertIn(
            "strong { font-weight: var(--weight-semibold); }", css
        )
        self.assertNotIn(".invitation-list strong", css)
        mobile_nav = self._rule(css, ".mobile-nav")
        self.assertIn("flex-wrap: wrap;", mobile_nav)
        task_list = self._rule(css, ".task-list")
        self.assertIn("grid-template-columns: minmax(0, 1fr);", task_list)
        self.assertIn("background: var(--paper);", task_list)
        self.assertIn("border: 1px solid var(--surface-border);", task_list)
        self.assertIn("border-radius: var(--surface-radius);", task_list)
        self.assertNotIn("overflow: hidden", task_list)
        task_card = self._rule(css, ".task-card")
        self.assertIn("background: var(--paper);", task_card)
        self.assertIn("min-width: 0;", task_card)
        self.assertNotIn("border-left", task_card)
        task_copy = self._rule(css, ".task-card-copy")
        self.assertIn("grid-template-columns: minmax(0, 1fr);", task_copy)
        self.assertIn("border-top: 1px solid var(--line-soft);", css)
        self.assertIn(
            ".task-card.is-archived { background: var(--surface-subtle); }", css
        )
        container_44 = css.split("@container (max-width: 44rem)", 1)[1].split(
            "@container (max-width: 42.5rem)", 1
        )[0]
        for snippet in (
            ".task-card {",
            ".task-card-copy { gap: 0.12rem; }",
            ".task-card-side { justify-items: start; width: 100%; gap: 0.25rem; }",
            ".page-context-header { flex-direction: column; align-items: flex-start; gap: 0.75rem; }",
        ):
            self.assertIn(snippet, container_44)
        container_52 = css.split("@container (max-width: 52rem)", 1)[1].split(
            "@container (max-width: 44rem)", 1
        )[0]
        media_60 = css.split("@media (max-width: 60em)", 1)[1].split(
            "@media (max-width: 42.5em)", 1
        )[0]
        self.assertNotIn(".task-card", container_52)
        self.assertNotIn(".task-card", media_60)
        h1_rule = self._rule(css, "h1")
        self.assertIn("overflow-wrap: break-word;", h1_rule)
        self.assertIn("word-break: normal;", h1_rule)
        self.assertNotIn("overflow-wrap: anywhere;", h1_rule)
        title_rule = self._rule(css, ".task-card .task-card-title")
        self.assertIn("min-width: 0;", title_rule)
        self.assertIn("overflow-wrap: break-word;", title_rule)
        self.assertIn("word-break: normal;", title_rule)
        self.assertNotIn("overflow-wrap: anywhere;", title_rule)
        title_link_rule = self._rule(css, ".task-card .task-card-title a")
        self.assertIn("display: inline-grid;", title_link_rule)
        self.assertIn("grid-template-columns: minmax(0, 1fr);", title_link_rule)
        self.assertIn("overflow-wrap: break-word;", title_link_rule)
        self.assertIn("word-break: normal;", title_link_rule)
        self.assertNotIn("overflow-wrap: anywhere;", title_link_rule)
        media_42_5 = css.split("@media (max-width: 42.5em)", 1)[1].split(
            "@media (max-width: 26.25em)", 1
        )[0]
        self.assertIn(
            ".page-context-header { align-items: flex-start; flex-direction: column; gap: 0.75rem; }",
            media_42_5,
        )
        self.assertIn(
            ".page-context-copy { flex: 0 0 auto; width: 100%; }",
            media_42_5,
        )
        self.assertIn(
            "background: var(--surface-subtle);", self._rule(css, ".history-note")
        )
        self.assertIn(
            ".task-rhythm-line { gap: 0.15rem 0.3rem; font-size: 0.78rem; line-height: 1.25; }",
            css,
        )
        self.assertIn("padding: 0.65rem 0.95rem;", css)
        self.assertNotIn(".nav-add-task", css)
        self.assertNotIn(".task-card.is-done-today", css)

    def test_css_guardrails_for_polish_items(self):
        css = self._css()
        self.assertIn(".invite-link .invite-warning", css)
        self.assertIn(".message-info { border: 1px solid var(--line);", css)
        self.assertIn(".button-quiet { min-height: 44px; padding: 0.55rem 0.85rem; border-color: var(--line-strong);", css)
        self.assertIn(".auth-switch a { min-height: 24px;", css)
        self.assertIn("overflow: hidden;", css)
        self.assertIn("-webkit-line-clamp: 2;", css)
        self.assertIn(".filter-group a.is-ancestor", css)
        self.assertIn(".calendar-day.is-today .calendar-date { background: var(--green); color: var(--on-primary);", css)
        self.assertIn(".calendar-entry.is-suggested .calendar-entry-link", css)
        self.assertIn("border: 1px dashed var(--green);", css)
        link_rule = self._rule(css, ".calendar-entry-link, .calendar-legend-chip")
        self.assertIn("overflow-wrap: break-word;", link_rule)
        self.assertIn("word-break: normal;", link_rule)
        self.assertIn("hyphens: auto;", link_rule)
        self.assertNotIn("overflow-wrap: anywhere;", link_rule)
        self.assertIn("align-items: flex-start;", self._rule(css, ".calendar-entry-link"))
        title_rule = self._rule(css, ".calendar-entry-title")
        self.assertIn("overflow-wrap: break-word;", title_rule)
        self.assertIn("word-break: normal;", title_rule)
        self.assertIn("hyphens: auto;", title_rule)
        self.assertNotIn("overflow-wrap: anywhere;", title_rule)
        self.assertRegex(
            css,
            r"\.calendar-entry\.is-archived \.calendar-entry-link,\s*"
            r"\.calendar-legend-chip\.is-archived \{[^}]*"
            r"border: 1px solid var\(--line-strong\);[^}]*"
            r"border-left: 3px solid var\(--line-strong\);[^}]*"
            r"background: var\(--surface-subtle\);",
        )
        archived_rule = self._rule(css, ".calendar-entry-archived")
        self.assertIn("white-space: nowrap;", archived_rule)
        self.assertIn("overflow-wrap: normal;", archived_rule)
        self.assertIn("word-break: normal;", archived_rule)
        self.assertNotIn("margin-left: 1.35rem", archived_rule)
        self.assertIn(
            ".task-card h2 a,\n    .task-card .task-card-title a { min-height: 44px; display: inline-grid; grid-template-columns: minmax(0, 1fr); align-items: center; max-width: 100%; overflow-wrap: break-word; word-break: normal; }",
            css,
        )
        base_title_link_rule = self._rule(css, ".task-card .task-card-title a")
        self.assertIn("min-height: 24px;", base_title_link_rule)
        self.assertIn("display: inline-grid;", base_title_link_rule)
        self.assertIn("grid-template-columns: minmax(0, 1fr);", base_title_link_rule)
        self.assertIn("align-items: center;", base_title_link_rule)
        self.assertIn("overflow-wrap: break-word;", base_title_link_rule)
        self.assertIn("word-break: normal;", base_title_link_rule)
        self.assertNotIn("overflow-wrap: anywhere;", base_title_link_rule)
        self.assertIn(".card-action-link {", css)
        self.assertIn("min-height: 28px;", self._rule(css, ".card-action-link"))
        self.assertIn("gap: 0.45rem;", self._rule(css, ".task-card .task-actions"))
        coarse_block = css.split("@media (any-pointer: coarse)", 1)[1].split(
            "@media (max-width: 60em)", 1
        )[0]
        self.assertIn(".card-action-link { min-height: 44px;", coarse_block)
        self.assertIn(
            ".task-card .task-card-side .task-actions { gap: 0.5rem 0.75rem; }",
            coarse_block,
        )
        self.assertIn(".date-chip.is-scheduled", css)
        self.assertIn("border-left: 4px double var(--scheduled-border);", css)
        self.assertIn(".date-chip.is-suggested", css)
        self.assertIn("border: 1px dashed var(--green);", self._rule(css, ".date-chip.is-suggested"))
        self.assertIn(".date-chip.is-unset", css)
        self.assertIn(".status-done-today", css)
        status_done_rule = self._rule(css, ".status-pill.status-done-today")
        self.assertIn("font-size: 0.78rem;", status_done_rule)
        self.assertIn("border-color: var(--green);", status_done_rule)
        self.assertIn("background: var(--forest-wash);", status_done_rule)
        self.assertNotIn(
            ".status-pill.status-done-today { border-color: var(--green); }",
            css,
        )
        self.assertIn(
            ".task-rhythm-line { gap: 0.15rem 0.3rem; font-size: 0.78rem; line-height: 1.25; }",
            css,
        )
        self.assertIn("padding: 0.65rem 0.95rem;", css)
        self.assertIn(".calendar-entry-icon { display: inline-flex; align-items: center; justify-content: center; flex: 0 0 auto; margin-top: 0.12em;", css)
        self.assertIn(".offline-state [data-offline-status]:not(:empty)", css)
        self.assertIn(".member-list li:last-child, .invitation-list li:last-child { border-bottom: 0; }", css)
        self.assertIn("min-height: 44px;", css)
        self.assertIn("padding-left: env(safe-area-inset-left);", css)
        self.assertIn("padding-right: env(safe-area-inset-right);", css)
        self.assertNotIn(".calendar-entry-kind", css)
        self.assertIn(".form-errors-summary", css)
        self.assertIn(".field input[aria-invalid=\"true\"]:focus-visible", css)
        self.assertIn(".required-mark", css)
        self.assertIn(".empty-state {\n    width: 100%;\n    max-width: 34rem;", css)
        self.assertIn(".auth-card, .form-card {\n    width: min(100%, 560px);", css)

    def test_completion_note_css_guardrails_and_markup_safety(self):
        css = self._css()
        self.assertIn(
            ".field textarea { min-height: 6.5rem; line-height: 1.5; resize: vertical; }",
            css,
        )
        note_text_rule = self._rule(css, ".history-card .history-note-text")
        self.assertIn("white-space: pre-wrap;", note_text_rule)
        self.assertIn("overflow-wrap: anywhere;", note_text_rule)
        self.assertIn("min-width: 0;", note_text_rule)
        self.assertIn(
            "background: var(--surface-subtle);",
            self._rule(css, ".history-note"),
        )
        note_change_rule = self._rule(css, ".revision-note-change")
        self.assertIn("flex-wrap: wrap;", note_change_rule)
        self.assertIn("overflow-wrap: anywhere;", note_change_rule)
        self.assertIn(
            "margin-top: 0.25rem;",
            self._rule(css, ".revision-note-full"),
        )
        self.assertIn(
            ".revision-note-full > summary { min-height: 44px; }",
            css.replace("\n", " "),
        )
        full_text_rule = self._rule(css, ".revision-note-full-text")
        self.assertIn("white-space: pre-wrap;", full_text_rule)
        self.assertIn("overflow-wrap: anywhere;", full_text_rule)
        self.assertIn("font-size: 0.82rem;", full_text_rule)
        indicator_rule = self._rule(css, ".calendar-entry-note")
        self.assertIn("display: inline-flex;", indicator_rule)
        self.assertIn("flex: 0 0 auto;", indicator_rule)
        self.assertIn(
            "width: 0.8rem;",
            self._rule(css, ".calendar-entry-note .icon"),
        )
        legend_rule = self._rule(css, ".calendar-legend-chip.is-note")
        self.assertIn("border: 1px solid var(--line);", legend_rule)
        self.assertIn("border-left: 3px solid var(--line-strong);", legend_rule)
        self.assertIn("background: var(--paper);", legend_rule)

        templates_dir = (
            Path(__file__).resolve().parents[1] / "templates" / "households"
        )
        for name in (
            "task_detail.html",
            "calendar.html",
            "_calendar_entry.html",
            "_icon.html",
        ):
            markup = (templates_dir / name).read_text(encoding="utf-8")
            self.assertNotIn("style=", markup, name)
            self.assertNotIn("<script", markup, name)
        task_detail = (templates_dir / "task_detail.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("{{ completion.note }}", task_detail)
        self.assertNotIn("{{ completion.note|", task_detail)
        self.assertNotIn("{{ revision.previous_note|safe", task_detail)
        self.assertNotIn("{{ revision.new_note|safe", task_detail)
        calendar_entry = (templates_dir / "_calendar_entry.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("Has note", calendar_entry)
        self.assertNotIn("completion.note", calendar_entry)


class ScheduledCssAndMarkupGuardTests(TestCase):
    def _css(self):
        return (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "app.css"
        ).read_text(encoding="utf-8")

    def _token(self, css, name):
        match = re.search(rf"{re.escape(name)}:\s*(#[0-9a-fA-F]{{6}});", css)
        self.assertIsNotNone(match, name)
        return match.group(1)

    def test_scheduled_tokens_and_contrast_ratios(self):
        css = self._css()
        amber_800 = self._token(css, "--color-amber-800")
        amber_700 = self._token(css, "--color-amber-700")
        wash = self._token(css, "--color-amber-wash")
        paper = self._token(css, "--color-white")
        ink_900 = self._token(css, "--color-ink-900")
        ink_600 = self._token(css, "--color-ink-600")
        self.assertEqual(amber_800, "#4a3510")
        self.assertEqual(amber_700, "#7d5a1c")
        self.assertEqual(wash, "#f5eedc")
        self.assertIn("--scheduled-ink: var(--color-amber-800);", css)
        self.assertIn("--scheduled-border: var(--color-amber-700);", css)
        self.assertIn("--scheduled-wash: var(--color-amber-wash);", css)
        for foreground in (amber_800, ink_900, ink_600):
            with self.subTest(foreground=foreground, background="scheduled-wash"):
                self.assertGreaterEqual(_contrast_ratio(foreground, wash), 4.5)
        self.assertGreaterEqual(_contrast_ratio(amber_700, paper), 4.5)

    def test_css_guardrails_for_scheduled_kind_forms_and_next_date_history(self):
        css = self._css()
        self.assertRegex(
            css,
            r"\.calendar-entry\.is-scheduled \.calendar-entry-link,\s*"
            r"\.calendar-legend-chip\.is-scheduled \{[^}]*"
            r"border: 1px solid var\(--scheduled-border\);[^}]*"
            r"border-left: 4px double var\(--scheduled-border\);[^}]*"
            r"background: var\(--scheduled-wash\);",
        )
        self.assertIn("border-left: 4px double", css)
        self.assertIn("[hidden] { display: none !important; }", css)
        for selector in (
            ".field-fieldset",
            ".field-legend",
            ".radio-group",
            ".radio-option",
            ".radio-option:has(input:checked)",
            '.radio-group[aria-invalid="true"] .radio-option',
            '.field .radio-option input[type="radio"]',
            ".task-next-date",
            ".task-next-date.is-unset",
            ".task-next-date-action",
            ".history-next-date",
            ".revision-next-date-change",
            ".revision-next-date-label",
            ".revision-next-date-empty",
            ".next-date-card li",
            ".tag-scheduled",
            ".tag-suggested",
            ".task-next-date-action a",
        ):
            with self.subTest(selector=selector):
                self.assertIn(selector, css)
        radio_rule = re.search(
            r'\.field \.radio-option input\[type="radio"\]\s*\{([^}]*)\}',
            css,
            re.S,
        )
        self.assertIsNotNone(radio_rule)
        self.assertIn("width: 1.15rem;", radio_rule.group(1))
        self.assertIn("height: 1.15rem;", radio_rule.group(1))
        self.assertIn("min-height: 0;", radio_rule.group(1))
        radio_option_rule = re.search(r"\.radio-option\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(radio_option_rule)
        self.assertIn("min-height: 44px;", radio_option_rule.group(1))
        self.assertIn("cursor: pointer;", radio_option_rule.group(1))
        tag_suggested_rule = re.search(
            r"\.tag-suggested\s*\{([^}]*)\}", css, re.S
        )
        self.assertIsNotNone(tag_suggested_rule)
        self.assertIn(
            "border: 1px dashed var(--green);",
            tag_suggested_rule.group(1),
        )
        self.assertIn("color: var(--ink);", tag_suggested_rule.group(1))
        self.assertIn("background: var(--paper);", tag_suggested_rule.group(1))
        for preserved in (
            ".calendar-entry.is-suggested .calendar-entry-link",
            "border: 1px dashed var(--green);",
            "border-left: 3px dashed var(--green);",
            ".calendar-entry.is-completed .calendar-entry-link",
            "border-left: 3px solid var(--green);",
            ".calendar-entry.is-archived .calendar-entry-link",
        ):
            self.assertIn(preserved, css)

    def test_csp_markup_safety_across_scheduling_templates(self):
        templates_dir = (
            Path(__file__).resolve().parents[1] / "templates" / "households"
        )
        for name in (
            "schedule.html",
            "_task_card.html",
            "task_form.html",
            "_task_rhythm_field.html",
            "completion_form.html",
            "_form_field.html",
            "task_detail.html",
            "calendar.html",
            "_calendar_entry.html",
            "_icon.html",
        ):
            markup = (templates_dir / name).read_text(encoding="utf-8")
            with self.subTest(template=name):
                self.assertNotIn("style=", markup)
                self.assertNotIn("<script", markup)
                self.assertIsNone(
                    re.search(r"\son[a-z]+\s*=", markup),
                    name,
                )

    def test_app_js_has_progressive_scheduling_mode_toggle_hook(self):
        app_js = (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "app.js"
        ).read_text(encoding="utf-8")
        for hook in (
            "[data-task-form]",
            "[data-interval-only-field]",
            "[data-rhythm-panel]",
            'input[name="scheduling_mode"]',
            'input[name="target_rhythm"]',
            "syncTargetRhythm",
            "syncSchedulingMode",
            "intervalField.hidden = isNextDate",
            'selected.value === "next_date"',
            '[role="radiogroup"]',
            'input[type="radio"]',
            ".weekday-chips",
            'input[type="checkbox"]:not(:disabled)',
            'candidate.closest("[hidden]")',
            "if (intervalField && intervalField.hidden)",
            'input[name="target_rhythm"]',
        ):
            with self.subTest(hook=hook):
                self.assertIn(hook, app_js)


class SchedulingFormMarkupTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="scheduling-form-user",
            password="Scheduling-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.client.force_login(self.user)

    def test_task_form_renders_accessible_radio_fieldset_and_interval_hook(self):
        response = self.client.get(reverse("task_create"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('<form method="post" class="form-stack" data-task-form>', html)
        self.assertIn('<fieldset class="field field-fieldset">', html)
        self.assertIn(
            '<legend class="field-legend" id="id_scheduling_mode_legend">Scheduling mode</legend>',
            html,
        )
        radiogroup = html.split('<div class="radio-group"', 1)[1].split(">", 1)[0]
        self.assertIn('id="id_scheduling_mode"', radiogroup)
        self.assertIn('role="radiogroup"', radiogroup)
        self.assertIn('aria-labelledby="id_scheduling_mode_legend"', radiogroup)
        self.assertIn('aria-describedby="id_scheduling_mode_helptext"', radiogroup)
        self.assertNotIn("aria-invalid", radiogroup)
        self.assertEqual(
            html.count('aria-describedby="id_scheduling_mode_helptext"'),
            1,
        )
        self.assertIn('id="id_scheduling_mode_helptext"', html)
        self.assertIn(
            "Choose whether HomeCycle estimates a suggested date from a target rhythm",
            html,
        )
        self.assertRegex(
            html,
            r'<label class="radio-option" for="id_scheduling_mode_0">'
            r'<input[^>]*value="interval"[^>]*>'
            r'<span>Suggest from target interval</span></label>',
        )
        self.assertRegex(
            html,
            r'<label class="radio-option" for="id_scheduling_mode_1">'
            r'<input[^>]*value="next_date"[^>]*>'
            r'<span>Set next date after each completion</span></label>',
        )
        radio_tags = [
            tag
            for tag in re.findall(r"<input[^>]*>", html)
            if 'name="scheduling_mode"' in tag
        ]
        self.assertEqual(len(radio_tags), 2)
        for tag in radio_tags:
            self.assertNotIn("aria-describedby", tag)
            self.assertNotIn("aria-invalid", tag)
        self.assertNotIn('<label for="id_scheduling_mode">', html)
        self.assertIn('<div class="rhythm-field-wrap" data-interval-only-field>', html)
        self.assertIn(
            "or lets you record an explicit next date after each completion.",
            html,
        )
        for rhythm_title, rhythm_desc in (
            ("Every day", "Suggest the next date the day after it's logged."),
            ("Weekly", "Suggest the next chosen weekday after the last completion."),
            ("Monthly", "Suggest the next chosen date after the last completion."),
            ("Every N days", "Suggest the next date N days after the last completion."),
            ("No target interval", "Track elapsed time only, without a suggested date."),
        ):
            with self.subTest(rhythm=rhythm_title):
                self.assertIn(f"<span class=\"radio-option-title\">{rhythm_title}</span>", html)
                self.assertIn(rhythm_desc, html)
        self.assertIn(
            '<legend class="field-legend" id="id_target_rhythm_legend">Target rhythm</legend>',
            html,
        )
        self.assertIn('id="id_rhythm_weekdays"', html)
        self.assertIn('name="rhythm_weekdays"', html)
        self.assertIn('id="id_rhythm_month_day"', html)
        self.assertIn('for="id_rhythm_month_day">Day of month</label>', html)
        self.assertIn('<option value="last">Last day</option>', html)
        self.assertIn('for="id_target_interval_days">Number of days</label>', html)
        self.assertIn('name="target_interval_days"', html)
        self.assertIn('class="input-compact"', html)
        self.assertIn('class="select-compact"', html)
        self.assertEqual(html.count('class="required-mark"'), 1)
        self.assertIn("Add a care task", html)
        self.assertIn("Add a shared record of when this care task was last done and how its next date is tracked.", html)

    def test_task_form_invalid_scheduling_mode_renders_inline_error_before_help(self):
        response = self.client.post(
            reverse("task_create"),
            {
                "name": "Broken task",
                "scheduling_mode": "bogus",
                "target_interval_days": "",
                "category_label": "",
                "subcategory_label": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Task.objects.filter(name="Broken task").exists())
        html = response.content.decode()
        self.assertIn('<fieldset class="field field-fieldset">', html)
        radiogroup = html.split('<div class="radio-group"', 1)[1].split(">", 1)[0]
        self.assertIn('role="radiogroup"', radiogroup)
        self.assertIn('aria-labelledby="id_scheduling_mode_legend"', radiogroup)
        self.assertIn(
            'aria-describedby="id_scheduling_mode_helptext id_scheduling_mode_error"',
            radiogroup,
        )
        self.assertIn('aria-invalid="true"', radiogroup)
        self.assertEqual(html.count('aria-invalid="true"'), 1)
        radio_tags = [
            tag
            for tag in re.findall(r"<input[^>]*>", html)
            if 'name="scheduling_mode"' in tag
        ]
        self.assertEqual(len(radio_tags), 2)
        for tag in radio_tags:
            self.assertNotIn("aria-describedby", tag)
            self.assertNotIn("aria-invalid", tag)
        self.assertIn('id="id_scheduling_mode_error"', html)
        self.assertIn('id="id_scheduling_mode_helptext"', html)
        self.assertLess(
            html.index('id="id_scheduling_mode_error"'),
            html.index('id="id_scheduling_mode_helptext"'),
        )
        self.assertNotIn("style=", html)


class TaskDetailDesignOverhaulTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="overhaul-member",
            password="Overhaul-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.client.force_login(self.user)
        self.today = timezone.localdate()

    def _task(self, name="Maki bath", **overrides):
        values = {"household": self.household, "name": name}
        values.update(overrides)
        return Task.objects.create(**values)

    def _templates(self):
        return Path(__file__).resolve().parents[1] / "templates" / "households"

    def _css(self):
        return (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "app.css"
        ).read_text(encoding="utf-8")

    def test_care_tasks_naming_and_preserved_filter_labels(self):
        empty_schedule = self.client.get(reverse("schedule"))
        empty_html = empty_schedule.content.decode()
        self.assertIn("<title>Care tasks · HomeCycle</title>", empty_html)
        self.assertIn('<h1 id="home-title" class="visually-hidden">Care tasks</h1>', empty_html)
        self.assertIn(
            f'<p class="context-title"><time datetime="{self.today.isoformat()}">',
            empty_html,
        )
        self.assertNotIn("See how long it has been since", empty_html)
        self.assertIn("No care tasks yet", empty_html)
        self.assertIn(
            "Add a care task to start a shared last-done record.", empty_html
        )
        self.assertIn('<a href="/" aria-current="page">Care tasks</a>', empty_html)
        self.assertNotIn("Archived tasks", empty_html)
        self.assertNotIn("Shared care task", empty_html)
        self.assertNotIn("No tasks yet", empty_html)

        task = self._task()
        no_done_html = self.client.get(reverse("schedule")).content.decode()
        self.assertIn(
            '<h2 id="active-tasks-heading" class="visually-hidden">Active care tasks</h2>',
            no_done_html,
        )
        Completion.objects.create(task=task, completed_on=self.today)
        archived = self._task(name="Retired care", archived_at=timezone.now())
        schedule_html = self.client.get(reverse("schedule")).content.decode()
        self.assertIn(
            '<section class="task-group task-group-done" aria-labelledby="done-today-heading">',
            schedule_html,
        )
        self.assertIn(
            '<h2 id="done-today-heading" class="task-group-heading">Done today <span class="task-group-count">(1)</span></h2>',
            schedule_html,
        )
        self.assertNotIn('id="active-tasks-heading"', schedule_html)
        self.assertIn('<a href="/" aria-current="page">Care tasks</a>', schedule_html)
        self.assertIn("Archived tasks", schedule_html)

        detail_html = self.client.get(
            reverse("task_detail", args=[task.pk])
        ).content.decode()
        self.assertIn("Back to care tasks", detail_html)
        self.assertIn('<a href="/" aria-current="page">Care tasks</a>', detail_html)

        archived_list = self.client.get(reverse("archived_tasks")).content.decode()
        self.assertIn("Back to care tasks", archived_list)
        self.assertIn('<a href="/" aria-current="page">Care tasks</a>', archived_list)
        self.assertIn('<h1 id="archive-title">Archived tasks</h1>', archived_list)

        invitation_html = self.client.get(
            reverse("invitation_accept", kwargs={"token": "missing-token"})
        ).content.decode()
        self.assertIn("Back to care tasks", invitation_html)
        for name, kwargs in (
            ("task_create", {}),
            ("task_edit", {"task_id": task.pk}),
            ("completion_create", {"task_id": task.pk}),
            ("archived_tasks", {}),
        ):
            with self.subTest(route=name):
                html = self.client.get(reverse(name, kwargs=kwargs)).content.decode()
                self.assertIn('<a href="/" aria-current="page">Care tasks</a>', html)

        self.assertTrue(archived.archived_at)
        calendar_html = self.client.get(reverse("calendar")).content.decode()
        self.assertIn("Filter tasks", calendar_html)
        self.assertIn('<h2 id="task-filter-title">Tasks</h2>', calendar_html)
        self.assertIn('<h2 id="undated-title">Undated tasks</h2>', calendar_html)

    def test_detail_eyebrow_category_path_and_no_duplicate_summary_category(self):
        task = self._task()
        uncategorized = self.client.get(
            reverse("task_detail", args=[task.pk])
        ).content.decode()
        self.assertNotIn("detail-meta-row", uncategorized)
        self.assertNotIn("Shared care task", uncategorized)
        summary = uncategorized.split('class="task-summary', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("task-kind", summary)

        category = TaskCategory.resolve(self.household, "Pets", "")
        task.category = category
        task.save()
        category_only = self.client.get(
            reverse("task_detail", args=[task.pk])
        ).content.decode()
        self.assertIn('<span class="detail-category">Pets</span>', category_only)
        self.assertIn('class="detail-meta-row"', category_only)
        self.assertNotIn("Shared care task", category_only)

        subcategory = TaskCategory.resolve(self.household, "Home", "Cleaning")
        task.category = subcategory
        task.save()
        parent_path = self.client.get(
            reverse("task_detail", args=[task.pk])
        ).content.decode()
        self.assertIn(
            '<span class="detail-category">Home '
            '<span class="detail-category-sep" aria-hidden="true">/</span> '
            'Cleaning</span>',
            parent_path,
        )
        self.assertNotIn("Shared care task", parent_path)

        task.archived_at = timezone.now()
        task.save(update_fields=("archived_at",))
        archived_html = self.client.get(
            reverse("task_detail", args=[task.pk])
        ).content.decode()
        self.assertIn('<span class="tag tag-archived">', archived_html)
        self.assertIn("Archived task", archived_html)
        self.assertIn("Home ", archived_html.split("detail-category", 1)[1])
        self.assertIn("Cleaning", archived_html)
        self.assertNotIn("Shared care task", archived_html)
        archived_summary = archived_html.split('class="task-summary', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("task-kind", archived_summary)

        uncategorized_archived = self._task(
            name="Uncategorized retired", archived_at=timezone.now()
        )
        no_category_html = self.client.get(
            reverse("task_detail", args=[uncategorized_archived.pk])
        ).content.decode()
        self.assertIn("Archived task", no_category_html)
        self.assertNotIn("detail-category", no_category_html)

    def test_detail_action_hierarchy_and_inline_archive_confirm(self):
        task = self._task()
        next_path = "/calendar/?month=2026-01"
        html = self.client.get(
            reverse("task_detail", args=[task.pk]), {"next": next_path}
        ).content.decode()
        self.assertLess(html.index("detail-back-nav"), html.index("page-heading"))
        self.assertIn('class="back-link"', html)
        self.assertIn("Back to calendar", html)
        heading = html.split('<section class="page-heading task-detail-heading"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Log completion", heading)
        self.assertIn("button-primary", heading)
        self.assertIn("Edit task", heading)
        self.assertIn("button-quiet", heading)
        self.assertNotIn("Archive task", heading)
        self.assertNotIn("Back to", heading)
        self.assertNotIn("Restore task", heading)
        self.assertIn(reverse("completion_create", args=[task.pk]), heading)
        self.assertIn(reverse("task_edit", args=[task.pk]), heading)
        self.assertIn("?next=/calendar/%3Fmonth%3D2026-01", heading)
        lifecycle = html.split('<section class="task-lifecycle"', 1)[1]
        self.assertIn('<details class="archive-confirm">', lifecycle)
        self.assertIn(
            '<summary class="button button-quiet button-danger">Archive task</summary>',
            lifecycle,
        )
        self.assertIn("Confirm archive", lifecycle)
        self.assertIn(
            f'<a class="button button-quiet" href="{reverse("task_detail", args=[task.pk])}?next=/calendar/%3Fmonth%3D2026-01" data-close-details>Cancel</a>',
            lifecycle,
        )
        self.assertNotIn('type="button" data-close-details', lifecycle)
        self.assertIn("csrfmiddlewaretoken", lifecycle)
        self.assertIn(f'action="{reverse("task_archive", args=[task.pk])}"', lifecycle)
        self.assertNotIn("data-confirm=", html)

        task.archived_at = timezone.now()
        task.save(update_fields=("archived_at",))
        archived_html = self.client.get(
            reverse("task_detail", args=[task.pk])
        ).content.decode()
        archived_heading = archived_html.split(
            '<section class="page-heading task-detail-heading"', 1
        )[1].split("</section>", 1)[0]
        self.assertIn("Restore task", archived_heading)
        self.assertIn("button-primary", archived_heading)
        self.assertNotIn("Log completion", archived_heading)
        self.assertNotIn("Edit task", archived_heading)
        self.assertNotIn("task-lifecycle", archived_html)
        self.assertNotIn("archive-confirm", archived_html)

    def test_summary_card_four_stats_and_next_date_precedence(self):
        interval_task = self._task(name="Interval care", target_interval_days=7)
        Completion.objects.create(
            task=interval_task, completed_on=self.today - timedelta(days=3)
        )
        html = self.client.get(
            reverse("task_detail", args=[interval_task.pk])
        ).content.decode()
        summary = html.split('class="task-summary', 1)[1].split("</section>", 1)[0]
        self.assertEqual(summary.count('class="summary-stat"'), 4)
        for label in ("Last done", "Rhythm", "Target", "Next"):
            self.assertIn(f'<dt class="stat-label">{label}</dt>', summary)
        self.assertIn("3 days ago", summary)
        self.assertIn("Not enough history", summary)
        self.assertIn("1 recorded completion (needs 3)", summary)
        self.assertIn("Every 7 days", summary)
        self.assertIn("Suggested next date", summary)
        self.assertIn("class=\"tag tag-suggested\"", summary)
        self.assertEqual(summary.count('class="summary-footnote"'), 1)
        self.assertIn("summary-footnote", summary)

        no_target_task = self._task(name="No target care")
        Completion.objects.create(task=no_target_task, completed_on=self.today)
        no_target_html = self.client.get(
            reverse("task_detail", args=[no_target_task.pk])
        ).content.decode()
        no_target_summary = no_target_html.split(
            'class="task-summary', 1
        )[1].split("</section>", 1)[0]
        self.assertIn("No target interval", no_target_summary)
        self.assertIn("No next date set", no_target_summary)
        self.assertNotIn("summary-footnote", no_target_summary)

        scheduled = self._task(
            name="Scheduled care",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        next_date = self.today + timedelta(days=5)
        completion = Completion.objects.create(
            task=scheduled,
            completed_on=self.today,
            next_date=next_date,
        )
        scheduled_html = self.client.get(
            reverse("task_detail", args=[scheduled.pk]),
            {"next": "/calendar/"},
        ).content.decode()
        scheduled_summary = scheduled_html.split(
            'class="task-summary', 1
        )[1].split("</section>", 1)[0]
        self.assertIn('<dt class="stat-label">Schedule</dt>', scheduled_summary)
        self.assertIn("Next date set after each completion", scheduled_summary)
        self.assertIn('<span class="visually-hidden">Next date: </span>', scheduled_summary)
        self.assertIn(f'<time datetime="{next_date.isoformat()}">', scheduled_summary)
        self.assertIn("tag-scheduled", scheduled_summary)
        self.assertIn("Scheduled", scheduled_summary)
        self.assertIn("Update next date", scheduled_summary)
        self.assertIn(
            f'{reverse("completion_edit", args=[scheduled.pk, completion.pk])}?next=/calendar/',
            scheduled_summary,
        )
        self.assertNotIn("summary-footnote", scheduled_summary)
        self.assertNotIn("Suggested next date", scheduled_summary)

        blank_scheduled = self._task(
            name="Blank scheduled",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        blank_html = self.client.get(
            reverse("task_detail", args=[blank_scheduled.pk])
        ).content.decode()
        blank_summary = blank_html.split('class="task-summary', 1)[1].split("</section>", 1)[0]
        self.assertIn("No next date set", blank_summary)
        self.assertIn("Set after logging a completion", blank_summary)
        self.assertNotIn("Set next date", blank_summary)
        self.assertNotIn("Update next date", blank_summary)

        blank_with_completion = self._task(
            name="Blank scheduled with completion",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        blank_completion = Completion.objects.create(
            task=blank_with_completion, completed_on=self.today
        )
        with_completion_html = self.client.get(
            reverse("task_detail", args=[blank_with_completion.pk])
        ).content.decode()
        self.assertIn("No next date set", with_completion_html)
        self.assertIn("Set next date", with_completion_html)
        self.assertNotIn("Set after logging a completion", with_completion_html)
        self.assertIn(
            reverse(
                "completion_edit",
                args=[blank_with_completion.pk, blank_completion.pk],
            ),
            with_completion_html,
        )

        interval_task.archived_at = timezone.now()
        interval_task.save(update_fields=("archived_at",))
        archived_html = self.client.get(
            reverse("task_detail", args=[interval_task.pk])
        ).content.decode()
        archived_summary = archived_html.split(
            'class="task-summary', 1
        )[1].split("</section>", 1)[0]
        self.assertEqual(archived_summary.count('class="summary-stat"'), 4)
        self.assertIn('<dt class="stat-label">Status</dt>', archived_summary)
        self.assertIn("Archived", archived_summary)
        self.assertIn("No upcoming dates", archived_summary)
        self.assertNotIn("Suggested next date", archived_summary)
        self.assertNotIn("task-suggestion", archived_summary)
        self.assertNotIn("task-next-date-action", archived_summary)
        self.assertNotIn("summary-footnote", archived_summary)
        self.assertNotIn('<dt class="stat-label">Next</dt>', archived_summary)

        scheduled.archived_at = timezone.now()
        scheduled.save(update_fields=("archived_at",))
        archived_scheduled_html = self.client.get(
            reverse("task_detail", args=[scheduled.pk])
        ).content.decode()
        self.assertNotIn("Next date:", archived_scheduled_html)
        self.assertNotIn("Update next date", archived_scheduled_html)
        self.assertNotIn("Set next date", archived_scheduled_html)
        self.assertNotIn("Suggested next date", archived_scheduled_html)

    def test_rhythm_strip_threshold_cap_modes_and_accessibility(self):
        sparse = self._task(name="Sparse care", target_interval_days=7)
        for index, offset in enumerate((0, 5)):
            if index == 0:
                Completion.objects.create(task=sparse, completed_on=self.today)
            else:
                Completion.objects.create(
                    task=sparse, completed_on=self.today - timedelta(days=offset)
                )
            response = self.client.get(reverse("task_detail", args=[sparse.pk]))
            self.assertIsNone(response.context["rhythm_strip"])
            self.assertNotIn("rhythm-section", response.content.decode())
        sparse2 = self._task(name="Sparse threshold care", target_interval_days=7)
        for offset in (20, 14, 9):
            Completion.objects.create(
                task=sparse2,
                completed_on=self.today - timedelta(days=offset),
            )
        threshold = self.client.get(reverse("task_detail", args=[sparse2.pk]))
        strip = threshold.context["rhythm_strip"]
        self.assertIsNotNone(strip)
        self.assertEqual(strip["total_count"], 3)
        self.assertEqual(strip["window_count"], 3)
        self.assertFalse(strip["is_capped"])
        self.assertTrue(strip["has_target"])
        self.assertEqual(strip["target_interval_days"], 7)
        self.assertEqual(strip["median_display"], "5.5 days")
        self.assertEqual(
            [node["kind"] for node in strip["nodes"]],
            ["recorded", "recorded", "recorded", "suggested"],
        )
        self.assertEqual(strip["nodes"][0]["gap_text"], "First recorded")
        self.assertIsNone(strip["nodes"][0]["gap_days"])
        self.assertEqual(strip["nodes"][1]["gap_text"], "6 days")
        self.assertEqual(strip["nodes"][1]["gap_short"], "6d")
        self.assertEqual(strip["nodes"][1]["target_comparison"], "1 day shorter than target")
        self.assertEqual(strip["nodes"][2]["gap_text"], "5 days")
        self.assertEqual(strip["nodes"][2]["target_comparison"], "2 days shorter than target")
        suggested_node = strip["nodes"][3]
        self.assertEqual(suggested_node["kind"], "suggested")
        self.assertEqual(suggested_node["gap_days"], 7)
        self.assertEqual(suggested_node["gap_short"], "7d")
        self.assertEqual(suggested_node["target_comparison"], "Matches target")
        self.assertEqual(suggested_node["sub_label"], "Suggested")
        self.assertTrue(strip["has_suggested_node"])
        self.assertFalse(strip["has_scheduled_node"])
        self.assertIn("3 recorded completions from", strip["accessible_summary"])
        self.assertIn(
            "Gaps between completions: 6 and 5 days (median 5.5 days; target: Every 7 days).",
            strip["accessible_summary"],
        )
        self.assertIn("Suggested next date:", strip["accessible_summary"])
        html = threshold.content.decode()
        self.assertIn('class="rhythm-section"', html)
        self.assertIn("Completion rhythm", html)
        self.assertIn('id="rhythm-summary"', html)
        self.assertIn("6d", html)
        self.assertIn('7d<span class="visually-hidden"> target</span>', html)
        self.assertNotIn('<span class="rhythm-gap-pill">7d target</span>', html)
        self.assertIn(
            '<div class="rhythm-table-wrap" tabindex="0" role="region" aria-label="Completion cadence table">',
            html,
        )
        self.assertIn("Recorded", html)
        self.assertIn("Suggested (estimate)", html)
        self.assertIn("View cadence table", html)
        self.assertIn("Compared to target", html)
        self.assertIn("1 day shorter than target", html)
        self.assertIn("Matches target", html)
        self.assertEqual(html.count('class="rhythm-item'), 4)
        self.assertNotIn("style=", html)

        capped = self._task(name="Capped care")
        for offset in range(1, 11):
            Completion.objects.create(
                task=capped,
                completed_on=self.today - timedelta(days=offset * 3),
            )
        capped_response = self.client.get(reverse("task_detail", args=[capped.pk]))
        capped_strip = capped_response.context["rhythm_strip"]
        self.assertTrue(capped_strip["is_capped"])
        self.assertEqual(capped_strip["total_count"], 10)
        self.assertEqual(capped_strip["window_count"], 8)
        self.assertEqual(len(capped_strip["nodes"]), 8)
        self.assertEqual(capped_strip["nodes"][0]["gap_text"], "First in window")
        self.assertIn(
            "Showing the 8 most recent of 10 recorded completions",
            capped_strip["accessible_summary"],
        )
        self.assertIn("Recent gaps:", capped_strip["accessible_summary"])
        capped_html = capped_response.content.decode()
        self.assertEqual(capped_html.count('class="rhythm-item'), 8)
        self.assertEqual(capped_html.count('class="history-card"'), 10)
        self.assertIn("First in window", capped_html)

        scheduled = self._task(
            name="Scheduled rhythm",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        for offset in (10, 5, 0):
            completion = Completion.objects.create(
                task=scheduled,
                completed_on=self.today - timedelta(days=offset),
                next_date=None if offset else self.today,
            )
        scheduled_response = self.client.get(
            reverse("task_detail", args=[scheduled.pk])
        )
        scheduled_strip = scheduled_response.context["rhythm_strip"]
        self.assertTrue(scheduled_strip["has_scheduled_node"])
        self.assertFalse(scheduled_strip["has_suggested_node"])
        scheduled_node = scheduled_strip["nodes"][-1]
        self.assertEqual(scheduled_node["kind"], "scheduled")
        self.assertEqual(scheduled_node["gap_days"], 0)
        self.assertEqual(scheduled_node["gap_short"], "0d")
        self.assertEqual(scheduled_node["gap_text"], "Same day")
        self.assertEqual(scheduled_node["status_label"], "Scheduled next date")
        self.assertEqual(scheduled_node["sub_label"], "Next date")
        self.assertIn("Scheduled next date:", scheduled_strip["accessible_summary"])
        scheduled_html = scheduled_response.content.decode()
        self.assertIn("Next date (scheduled)", scheduled_html)
        self.assertIn("is-scheduled", scheduled_html)
        self.assertIn("0d", scheduled_html)
        self.assertIn('<span class="rhythm-mobile-gap">Same day</span>', scheduled_html)
        self.assertNotIn("Compared to target", scheduled_html)
        self.assertNotIn("summary-footnote", scheduled_html)

        scheduled_later = self._task(
            name="Scheduled later rhythm",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        for offset in (12, 7, 0):
            Completion.objects.create(
                task=scheduled_later,
                completed_on=self.today - timedelta(days=offset),
                next_date=(
                    self.today + timedelta(days=5) if offset == 0 else None
                ),
            )
        scheduled_later_response = self.client.get(
            reverse("task_detail", args=[scheduled_later.pk])
        )
        later_node = scheduled_later_response.context["rhythm_strip"]["nodes"][-1]
        self.assertEqual(later_node["kind"], "scheduled")
        self.assertEqual(later_node["gap_days"], 5)
        self.assertEqual(later_node["gap_text"], "5 days")
        later_html = scheduled_later_response.content.decode()
        self.assertIn(
            '<span class="rhythm-mobile-gap">5 days after previous</span>',
            later_html,
        )

        max_task = self._task(
            name="Max date rhythm",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        Completion.objects.create(
            task=max_task,
            completed_on=self.today - timedelta(days=10),
        )
        Completion.objects.create(
            task=max_task,
            completed_on=self.today - timedelta(days=5),
        )
        Completion.objects.create(
            task=max_task,
            completed_on=self.today,
            next_date=date.max,
        )
        max_response = self.client.get(reverse("task_detail", args=[max_task.pk]))
        self.assertEqual(max_response.status_code, 200)
        max_strip = max_response.context["rhythm_strip"]
        max_node = max_strip["nodes"][-1]
        self.assertEqual(max_node["kind"], "scheduled")
        self.assertEqual(max_node["date"], date.max)
        self.assertEqual(max_node["gap_days"], (date.max - self.today).days)
        self.assertIn('datetime="9999-12-31"', max_response.content.decode())

        cross_year_task = self._task(name="Cross year care")
        for completed in (
            date(2025, 12, 30),
            date(2026, 1, 1),
            date(2026, 1, 3),
        ):
            Completion.objects.create(task=cross_year_task, completed_on=completed)
        cross_year_response = self.client.get(
            reverse("task_detail", args=[cross_year_task.pk])
        )
        cross_nodes = cross_year_response.context["rhythm_strip"]["nodes"]
        self.assertEqual(cross_nodes[0]["date_short"], "Dec 30, 2025")
        self.assertEqual(cross_nodes[1]["date_short"], "Jan 1, 2026")
        self.assertEqual(cross_nodes[2]["date_short"], "Jan 3")
        cross_html = cross_year_response.content.decode()
        self.assertIn('<span class="rhythm-date-short">Dec 30, 2025</span>', cross_html)
        self.assertIn('<span class="rhythm-date-short">Jan 1, 2026</span>', cross_html)

        archived_task = self._task(name="Archived rhythm", target_interval_days=6)
        for offset in (30, 24, 18, 12):
            Completion.objects.create(
                task=archived_task,
                completed_on=self.today - timedelta(days=offset),
                attributed_to=self.user,
            )
        archived_task.archived_at = timezone.now()
        archived_task.save(update_fields=("archived_at",))
        archived_response = self.client.get(
            reverse("task_detail", args=[archived_task.pk])
        )
        archived_strip = archived_response.context["rhythm_strip"]
        self.assertIsNotNone(archived_strip)
        self.assertEqual(len(archived_strip["nodes"]), 4)
        self.assertTrue(all(node["kind"] == "recorded" for node in archived_strip["nodes"]))
        self.assertFalse(archived_strip["has_suggested_node"])
        self.assertFalse(archived_strip["has_scheduled_node"])
        self.assertNotIn("Suggested next date", archived_strip["accessible_summary"])
        self.assertNotIn("Scheduled next date", archived_strip["accessible_summary"])
        archived_html = archived_response.content.decode()
        self.assertIn('class="rhythm-section"', archived_html)
        self.assertEqual(archived_html.count('class="rhythm-item'), 4)
        self.assertNotIn("Suggested (estimate)", archived_html)

    def test_history_rows_relative_gaps_attribution_and_unique_action_labels(self):
        task = self._task(name="History care", target_interval_days=4)
        oldest_date = self.today - timedelta(days=5)
        middle_date = self.today - timedelta(days=1)
        newest = Completion.objects.create(
            task=task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Initial short note",
        )
        Completion.objects.create(
            task=task,
            completed_on=middle_date,
            attributed_to=None,
        )
        Completion.objects.create(
            task=task,
            completed_on=oldest_date,
            attributed_to=self.user,
            next_date=self.today - timedelta(days=4),
        )
        edit_response = self.client.post(
            reverse("completion_edit", args=[task.pk, newest.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "Updated <script>window.__history_xss = true</script> note",
            },
        )
        self.assertEqual(edit_response.status_code, 302)
        detail = self.client.get(reverse("task_detail", args=[task.pk]))
        html = detail.content.decode()
        self.assertNotIn("Completion <time", html)
        self.assertGreaterEqual(html.count('class="history-row-title"'), 3)
        self.assertIn('<span class="history-relative">Today</span>', html)
        self.assertIn('<span class="history-relative">1 day ago</span>', html)
        self.assertIn('<span class="history-relative">5 days ago</span>', html)
        self.assertIn('<span class="history-gap">1 day after previous</span>', html)
        self.assertIn('<span class="history-gap">4 days after previous</span>', html)
        self.assertIn('<span class="history-gap">First recorded</span>', html)
        self.assertIn("Recorded by overhaul-member", html)
        self.assertIn("No member attributed", html)
        self.assertIn(
            f'Recorded next date: <time datetime="{(self.today - timedelta(days=4)).isoformat()}">',
            html,
        )
        self.assertIn("Edited", html)
        self.assertIn("Correction history (1)", html)
        self.assertIn(
            "Updated &lt;script&gt;window.__history_xss = true&lt;/script&gt; note",
            html,
        )
        self.assertNotIn("<script>window.__history_xss", html)
        self.assertIn(
            f'aria-label="Correct completion on {self.today.strftime("%b %-d, %Y")}"',
            html,
        )
        self.assertIn(
            f'aria-label="Correct completion on {middle_date.strftime("%b %-d, %Y")}"',
            html,
        )
        self.assertIn(
            f'aria-label="Correct completion on {oldest_date.strftime("%b %-d, %Y")}"',
            html,
        )
        self.assertEqual(html.count('aria-label="Correct completion on '), 3)
        self.assertIn(
            f'aria-label="Undo correction on {self.today.strftime("%b %-d, %Y")}"',
            html,
        )
        self.assertEqual(html.count('aria-label="Undo correction on '), 1)
        self.assertIn('class="history-row-actions"', html)

        form_html = self.client.get(
            reverse("completion_create", args=[task.pk])
        ).content.decode()
        self.assertIn('<label for="id_attributed_to">Recorded by</label>', form_html)
        self.assertIn("No member attributed", form_html)

        calendar = self.client.get(
            reverse("calendar"),
            {"month": self.today.strftime("%Y-%m")},
        )
        entries = [
            entry
            for day in calendar.context["days"]
            for entry in day["entries"]
            if entry["kind"] == "completed"
        ]
        metas = [entry["meta"] for entry in entries]
        self.assertIn("Recorded by overhaul-member", metas)
        self.assertNotIn("Completed by overhaul-member", metas)

        single = self._task(name="Single history care")
        Completion.objects.create(
            task=single,
            completed_on=self.today,
            attributed_to=None,
        )
        single_html = self.client.get(
            reverse("task_detail", args=[single.pk])
        ).content.decode()
        self.assertNotIn("history-gap", single_html)
        self.assertNotIn("First recorded", single_html)
        self.assertIn("No member attributed", single_html)

    def test_followup_hardening_contracts_for_rhythm_table_archive_and_targets(self):
        task = self._task(name="Dense cross-year care", target_interval_days=7)
        for offset in (40, 32, 25, 18, 12, 7, 3, 0):
            Completion.objects.create(
                task=task,
                completed_on=self.today - timedelta(days=offset),
            )
        detail = self.client.get(reverse("task_detail", args=[task.pk]))
        html = detail.content.decode()
        self.assertIn(
            '<span class="rhythm-gap-pill">7d<span class="visually-hidden"> target</span></span>',
            html,
        )
        self.assertNotIn('<span class="rhythm-gap-pill">7d target</span>', html)
        self.assertIn(
            '<div class="rhythm-table-wrap" tabindex="0" role="region" aria-label="Completion cadence table">',
            html,
        )
        self.assertRegex(
            html,
            r'<a class="button button-quiet" href="/tasks/\d+/" data-close-details>Cancel</a>',
        )
        self.assertNotIn('type="button" data-close-details', html)

        next_task = self._task(
            name="Next date target",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        latest = Completion.objects.create(
            task=next_task,
            completed_on=self.today,
            next_date=self.today + timedelta(days=4),
        )
        next_html = self.client.get(
            reverse("task_detail", args=[next_task.pk])
        ).content.decode()
        self.assertIn(
            f'<p class="stat-action task-next-date-action"><a href="{reverse("completion_edit", args=[next_task.pk, latest.pk])}">Update next date</a></p>',
            next_html,
        )

        css = self._css()
        self.assertIn(
            ".stat-action a { display: inline-flex; align-items: center; min-height: 24px; }",
            css,
        )
        strip_rule = re.search(r"\.rhythm-strip\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(strip_rule)
        self.assertIn("position: relative;", strip_rule.group(1))
        self.assertIn("max-width: 100%;", strip_rule.group(1))
        self.assertIn("overflow-x: auto;", strip_rule.group(1))
        item_rule = re.search(r"\.rhythm-item\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(item_rule)
        self.assertIn("flex: 1 1 auto;", item_rule.group(1))
        self.assertIn("min-width: max-content;", item_rule.group(1))
        connector_rule = re.search(r"\.rhythm-connector\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(connector_rule)
        self.assertIn("min-width: fit-content;", connector_rule.group(1))
        self.assertIn("height: 1.5rem;", connector_rule.group(1))
        self.assertIn("margin-top: 0;", connector_rule.group(1))
        self.assertIn(
            ".rhythm-node-wrap > .rhythm-dot { margin-top: calc((1.5rem - 12px) / 2); }",
            css,
        )
        self.assertIn(
            ".rhythm-table-wrap { overflow-x: auto; max-width: 100%; margin-top: 0.6rem; }",
            css,
        )
        table_rule = re.search(r"\.rhythm-table\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(table_rule)
        self.assertIn("table-layout: auto;", table_rule.group(1))
        self.assertIn("min-width: 26rem;", table_rule.group(1))
        self.assertNotIn("table-layout: fixed;", table_rule.group(1))
        cell_rule = re.search(
            r"\.rhythm-table th, \.rhythm-table td\s*\{([^}]*)\}", css, re.S
        )
        self.assertIsNotNone(cell_rule)
        self.assertIn("overflow-wrap: normal;", cell_rule.group(1))
        self.assertIn("word-break: normal;", cell_rule.group(1))
        self.assertNotIn("overflow-wrap: anywhere;", cell_rule.group(1))
        self.assertIn(
            ".rhythm-table th:first-child, .rhythm-table td:first-child, .rhythm-table th:nth-child(3), .rhythm-table td:nth-child(3) { white-space: nowrap; }",
            re.sub(r"\s+", " ", css),
        )
        self.assertIn("@container (max-width: 54rem)", css)
        self.assertNotIn("@container (max-width: 48rem)", css)
        self.assertNotIn("--button-pad-y", css)
        coarse = css.split("@media (any-pointer: coarse)", 1)[1].split(
            "@media (max-width: 60em)", 1
        )[0]
        self.assertIn("min-height: 44px;", re.sub(r"\s+", " ", coarse))

        app_js = (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "app.js"
        ).read_text(encoding="utf-8")
        handler = app_js.split('document.addEventListener("click"', 1)[1]
        self.assertIn("[data-close-details]", handler)
        self.assertLess(
            handler.index("event.preventDefault();"),
            handler.index("details.open = false;"),
        )

    def test_overhaul_csp_css_and_js_guardrails(self):
        templates_dir = self._templates()
        for name in (
            "task_detail.html",
            "schedule.html",
            "_task_card.html",
            "archived_tasks.html",
            "invitation_unavailable.html",
            "_icon.html",
            "_nav_links.html",
        ):
            markup = (templates_dir / name).read_text(encoding="utf-8")
            with self.subTest(template=name):
                self.assertNotIn("style=", markup)
                self.assertNotIn("<script", markup)
                self.assertIsNone(re.search(r"\son[a-z]+\s*=", markup), name)
        task_detail = (templates_dir / "task_detail.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("{{ completion.note }}", task_detail)
        self.assertNotIn("{{ completion.note|", task_detail)
        self.assertNotIn("{{ revision.previous_note|safe", task_detail)
        self.assertNotIn("{{ revision.new_note|safe", task_detail)
        self.assertNotIn("data-confirm", task_detail)
        self.assertIn("data-close-details", task_detail)

        css = self._css()
        self.assertIn("--prose-measure: 65ch;", css)
        self.assertNotIn("--button-pad-y", css)
        note_rule = re.search(r"\.history-note\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(note_rule)
        self.assertIn("max-width: var(--prose-measure);", note_rule.group(1))
        self.assertIn("background: var(--surface-subtle);", note_rule.group(1))
        empty_rule = re.search(r"\.history-empty\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(empty_rule)
        self.assertIn("margin: 0.5rem auto 0;", empty_rule.group(1))
        self.assertIn("@container (max-width: 54rem)", css)
        self.assertNotIn("@container (max-width: 48rem)", css)
        vertical_block = css.split("@container (max-width: 54rem)", 1)[1].split(
            "@container (max-width: 42.5rem)", 1
        )[0]
        self.assertIn(".rhythm-strip { display: grid;", vertical_block)
        self.assertIn(".rhythm-connector { display: none; }", vertical_block)
        self.assertIn(".rhythm-date-full { display: inline; }", vertical_block)
        self.assertIn(".rhythm-item.is-outgoing-suggested::before", vertical_block)
        self.assertIn("@container (max-width: 52rem)", css)
        two_col = css.split("@container (max-width: 52rem)", 1)[1].split(
            "@container (max-width: 54rem)", 1
        )[0]
        self.assertIn(
            ".summary-stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }",
            two_col,
        )
        self.assertIn("@container (max-width: 30rem)", css)
        one_col = css.split("@container (max-width: 30rem)", 1)[1].split(
            "@container (max-width: 26.25rem)", 1
        )[0]
        self.assertIn(
            ".summary-stats { grid-template-columns: minmax(0, 1fr);",
            one_col,
        )
        for snippet in (
            ".rhythm-connector.is-suggested .rhythm-connector-line { border-top: 2px dashed var(--green); }",
            ".rhythm-connector.is-scheduled .rhythm-connector-line { border-top: 2px solid var(--scheduled-border); }",
            ".rhythm-dot.is-recorded { background: var(--green); }",
            ".rhythm-dot.is-suggested { width: 14px; height: 14px; border: 2px dashed var(--green); background: var(--paper); }",
            ".rhythm-dot.is-scheduled { width: 14px; height: 14px; border: 2px solid var(--scheduled-border); background: var(--scheduled-wash);",
            ".rhythm-gap-pill {",
            ".stat-label { color: var(--ink-muted); font-size: 0.8rem; font-weight: 500; }",
            ".archive-confirm-panel {",
            "border-left: 4px solid var(--danger);",
            "background: var(--danger-wash);",
            ".row-action {",
            "min-height: 36px;",
        ):
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, css)
        stat_label_rule = re.search(r"\.stat-label\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(stat_label_rule)
        self.assertNotIn("text-transform: uppercase", stat_label_rule.group(1))
        stat_value_rule = re.search(r"\.stat-value\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(stat_value_rule)
        self.assertIn("font-variant-numeric: tabular-nums;", stat_value_rule.group(1))
        coarse = css.split("@media (any-pointer: coarse)", 1)[1].split(
            "@media (max-width: 60em)", 1
        )[0]
        normalized_coarse = re.sub(r"\s+", " ", coarse)
        self.assertIn(".back-link, .row-action { min-height: 44px; min-width: 44px; }", normalized_coarse)
        self.assertIn(".archive-confirm > summary, .rhythm-table-disclosure > summary { min-height: 44px; }", normalized_coarse)
        self.assertIn(".revision-note-full > summary { min-height: 44px; }", normalized_coarse)
        self.assertIn(".history-row-actions {", css)

        app_js = (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "app.js"
        ).read_text(encoding="utf-8")
        for hook in (
            'form[data-confirm]',
            "[data-close-details]",
            "event.preventDefault();",
            'event.key !== "Escape"',
            'details.archive-confirm[open]',
            "details.open = false",
            "summary.focus()",
        ):
            with self.subTest(hook=hook):
                self.assertIn(hook, app_js)

        tokens = {
            name: re.search(
                rf"{re.escape(name)}:\s*(#[0-9a-fA-F]{{6}});", css
            ).group(1)
            for name in (
                "--color-white",
                "--color-bone-100",
                "--color-forest-700",
                "--color-forest-800",
                "--color-ink-900",
                "--color-ink-600",
                "--color-line-strong",
                "--color-amber-800",
                "--color-amber-700",
            )
        }
        self.assertGreaterEqual(
            _contrast_ratio(tokens["--color-ink-600"], tokens["--color-white"]),
            4.5,
        )
        self.assertGreaterEqual(
            _contrast_ratio(tokens["--color-ink-900"], tokens["--color-bone-100"]),
            4.5,
        )
        self.assertGreaterEqual(
            _contrast_ratio(tokens["--color-forest-700"], tokens["--color-white"]),
            3.0,
        )
        self.assertGreaterEqual(
            _contrast_ratio(tokens["--color-line-strong"], tokens["--color-white"]),
            3.0,
        )
        self.assertGreaterEqual(
            _contrast_ratio(tokens["--color-amber-800"], tokens["--color-white"]),
            4.5,
        )
        self.assertGreaterEqual(
            _contrast_ratio(tokens["--color-amber-700"], tokens["--color-white"]),
            4.5,
        )


class CareTasksLandingRedesignTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="landing-redesign-user",
            password="Landing-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.client.force_login(self.user)
        self.today = timezone.localdate()

    def _task(self, name, **overrides):
        values = {"household": self.household, "name": name}
        values.update(overrides)
        return Task.objects.create(**values)

    def _card(self, html, task):
        match = re.search(
            rf'<article[^>]*aria-labelledby="task-title-{task.pk}"[^>]*>.*?</article>',
            html,
            re.S,
        )
        self.assertIsNotNone(match, task.name)
        return match.group(0)

    def test_format_schedule_overview_helper(self):
        self.assertEqual(format_schedule_overview(0, 0), "")
        self.assertEqual(format_schedule_overview(0, 1), "1 task up next")
        self.assertEqual(format_schedule_overview(0, 5), "5 tasks up next")
        self.assertEqual(format_schedule_overview(1, 0), "1 task done today")
        self.assertEqual(format_schedule_overview(3, 0), "All 3 done today")
        self.assertEqual(
            format_schedule_overview(1, 1), "1 done today · 1 up next"
        )
        self.assertEqual(
            format_schedule_overview(2, 5), "2 done today · 5 up next"
        )

    def test_format_day_count_helper(self):
        self.assertEqual(format_day_count(1), "1 day")
        self.assertEqual(format_day_count(1.0), "1 day")
        self.assertEqual(format_day_count(0), "0 days")
        self.assertEqual(format_day_count(2), "2 days")
        self.assertEqual(format_day_count(4.0), "4 days")
        self.assertEqual(format_day_count(3.5), "3.5 days")
        self.assertEqual(format_day_count(45), "45 days")
        self.assertEqual(format_day_count(None), "")
        for value in (True, False):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    format_day_count(value)

    def test_schedule_done_today_pinning_newest_first_and_remaining_order(self):
        now = timezone.now()
        done_old = self._task("Done old")
        done_mid = self._task("Done mid")
        done_new = self._task("Done new")
        done_tie_a = self._task("Done tie A")
        done_tie_b = self._task("Done tie B")
        for task, stamp in (
            (done_old, now - timedelta(hours=3)),
            (done_mid, now - timedelta(hours=2)),
            (done_new, now - timedelta(hours=1)),
            (done_tie_a, now),
            (done_tie_b, now),
        ):
            completion = Completion.objects.create(task=task, completed_on=self.today)
            Completion.objects.filter(pk=completion.pk).update(updated_at=stamp)

        zeta = self._task("Zeta never")
        alpha = self._task("Alpha never")
        overdue = self._task(
            "Overdue next", scheduling_mode=Task.SchedulingMode.NEXT_DATE
        )
        Completion.objects.create(
            task=overdue,
            completed_on=self.today - timedelta(days=5),
            next_date=self.today - timedelta(days=2),
        )
        future = self._task(
            "Future next", scheduling_mode=Task.SchedulingMode.NEXT_DATE
        )
        Completion.objects.create(
            task=future,
            completed_on=self.today - timedelta(days=4),
            next_date=self.today + timedelta(days=1),
        )
        near = self._task("Near suggested", target_interval_days=2)
        Completion.objects.create(
            task=near, completed_on=self.today - timedelta(days=2)
        )
        undated_b = self._task("Undated B")
        Completion.objects.create(
            task=undated_b, completed_on=self.today - timedelta(days=1)
        )
        undated_a = self._task("Undated A")
        Completion.objects.create(
            task=undated_a, completed_on=self.today - timedelta(days=1)
        )

        response = self.client.get(reverse("schedule"))
        done = response.context["done_today_tasks"]
        remaining = response.context["remaining_tasks"]
        self.assertEqual(
            [task.name for task in done],
            ["Done tie B", "Done tie A", "Done new", "Done mid", "Done old"],
        )
        self.assertEqual(
            [task.name for task in remaining],
            [
                "Alpha never",
                "Zeta never",
                "Overdue next",
                "Near suggested",
                "Future next",
                "Undated A",
                "Undated B",
            ],
        )
        self.assertEqual(
            [task.name for task in response.context["tasks"]],
            [task.name for task in done] + [task.name for task in remaining],
        )
        active_pks = {
            task.pk
            for task in Task.objects.filter(
                household=self.household, archived_at__isnull=True
            )
        }
        done_pks = {task.pk for task in done}
        remaining_pks = {task.pk for task in remaining}
        self.assertEqual(done_pks & remaining_pks, set())
        self.assertEqual(done_pks | remaining_pks, active_pks)
        self.assertEqual(len(active_pks), 12)
        self.assertTrue({zeta.pk, alpha.pk, near.pk, undated_a.pk, undated_b.pk} <= active_pks)
        html = response.content.decode()
        for task in [*done, *remaining]:
            self.assertEqual(html.count(f'id="task-title-{task.pk}"'), 1)

        edited = self._task("Edited into today")
        edited_completion = Completion.objects.create(
            task=edited, completed_on=self.today - timedelta(days=1)
        )
        Completion.objects.filter(pk=edited_completion.pk).update(
            updated_at=now - timedelta(days=1)
        )
        response = self.client.post(
            reverse("completion_edit", args=[edited.pk, edited_completion.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        pinned = self.client.get(reverse("schedule"))
        self.assertEqual(pinned.context["done_today_tasks"][0].pk, edited.pk)

        next_updated = self._task(
            "Next updated", scheduling_mode=Task.SchedulingMode.NEXT_DATE
        )
        next_completion = Completion.objects.create(
            task=next_updated, completed_on=self.today
        )
        Completion.objects.filter(pk=next_completion.pk).update(
            updated_at=now - timedelta(days=2)
        )
        self.client.post(
            reverse("completion_edit", args=[next_updated.pk, next_completion.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": "",
                "next_date": (self.today + timedelta(days=9)).isoformat(),
            },
        )
        pinned = self.client.get(reverse("schedule"))
        self.assertEqual(pinned.context["done_today_tasks"][0].pk, next_updated.pk)

    def test_schedule_four_states_empty_zero_done_mixed_and_all_done_today(self):
        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertIn('<section class="empty-state" aria-labelledby="empty-title">', html)
        self.assertIn('<h2 id="empty-title">No care tasks yet</h2>', html)
        self.assertNotIn(">Add a task</a>", html)
        self.assertNotIn("Archived tasks", html)

        archived = self._task(name="Old archived", archived_at=timezone.now())
        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertIn("No care tasks yet", html)
        self.assertIn("Archived tasks", html)

        active_one = self._task("Active one", target_interval_days=7)
        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertIn(">Add a task</a>", html)
        self.assertNotIn('id="done-today-heading"', html)
        self.assertIn(
            '<h2 id="active-tasks-heading" class="visually-hidden">Active care tasks</h2>',
            html,
        )
        self.assertNotIn('class="empty-state"', html)
        self.assertIn(f'id="task-title-{active_one.pk}"', html)

        active_two = self._task("Active two", target_interval_days=7)
        Completion.objects.create(task=active_one, completed_on=self.today)
        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertIn(
            '<h2 id="done-today-heading" class="task-group-heading">Done today <span class="task-group-count">(1)</span></h2>',
            html,
        )
        self.assertIn(
            '<h2 id="remaining-tasks-heading" class="task-group-heading">Up next</h2>',
            html,
        )
        self.assertNotIn('id="active-tasks-heading"', html)
        self.assertEqual(html.count(f'id="task-title-{active_one.pk}"'), 1)
        self.assertEqual(html.count(f'id="task-title-{active_two.pk}"'), 1)

        Completion.objects.create(task=active_two, completed_on=self.today)
        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertIn(
            '<h2 id="done-today-heading" class="task-group-heading">Done today <span class="task-group-count">(2)</span></h2>',
            html,
        )
        self.assertNotIn('id="remaining-tasks-heading"', html)
        self.assertNotIn("Up next", html)
        self.assertNotIn('class="empty-state"', html)
        self.assertIn("Archived tasks", html)
        self.assertTrue(archived.archived_at)

    def test_far_future_next_date_full_form_and_quick_log_pin_to_top_with_safe_next(self):
        vet = self._task(
            "Maki vet", scheduling_mode=Task.SchedulingMode.NEXT_DATE
        )
        herbs = self._task("Water Indoor Herbs", target_interval_days=1)

        response = self.client.post(
            reverse("completion_create", args=[vet.pk]) + "?next=/",
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": "9999-12-31",
                "note": "",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.redirect_chain, [("/", 302)])
        self.assertContains(response, "Completion recorded.")
        self.assertEqual(response.context["done_today_tasks"][0].pk, vet.pk)
        html = response.content.decode()
        self.assertIn(
            f'<time datetime="9999-12-31">Dec 31, 9999</time>', html
        )
        self.assertIn("date-chip is-scheduled task-next-date", html)

        response = self.client.post(
            reverse("completion_create", args=[herbs.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "log_today": "1",
                "next": "/",
            },
            follow=True,
        )
        self.assertEqual(response.redirect_chain, [("/", 302)])
        self.assertContains(response, "Completion recorded for Water Indoor Herbs.")
        done = response.context["done_today_tasks"]
        self.assertEqual([task.pk for task in done], [herbs.pk, vet.pk])

        unsafe_task = self._task("Unsafe redirect task", target_interval_days=3)
        for unsafe_next in ("https://evil.example/", "//evil.example/"):
            with self.subTest(unsafe_next=unsafe_next):
                Completion.objects.filter(task=unsafe_task).delete()
                response = self.client.post(
                    reverse("completion_create", args=[unsafe_task.pk]),
                    {
                        "completed_on": self.today.isoformat(),
                        "attributed_to": str(self.user.pk),
                        "log_today": "1",
                        "next": unsafe_next,
                    },
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(
                    response["Location"],
                    reverse("task_detail", args=[unsafe_task.pk]),
                )

    def test_cadence_singular_and_plural_grammar_across_landing_detail_and_rhythm(self):
        one = self._task("One day care", target_interval_days=1)
        for offset in (0, 1, 2):
            Completion.objects.create(
                task=one, completed_on=self.today - timedelta(days=offset)
            )
        fractional = self._task("Fractional care", target_interval_days=4)
        for offset in (0, 3, 7):
            Completion.objects.create(
                task=fractional, completed_on=self.today - timedelta(days=offset)
            )
        long_running = self._task("Long running care", target_interval_days=45)
        for offset in (0, 45, 90):
            Completion.objects.create(
                task=long_running,
                completed_on=self.today - timedelta(days=offset),
            )
        one_date = self._task("One date care", target_interval_days=7)
        Completion.objects.create(task=one_date, completed_on=self.today)
        two_dates = self._task("Two dates care", target_interval_days=7)
        for offset in (0, 5):
            Completion.objects.create(
                task=two_dates, completed_on=self.today - timedelta(days=offset)
            )
        zero = self._task("Zero history care")

        response = self.client.get(reverse("schedule"))
        html = response.content.decode()

        def card(task):
            return self._card(html, task)

        self.assertIn("Target: Every day", card(one))
        self.assertIn("Usually every 1 day", card(one))
        self.assertIn("3 recorded", card(one))
        self.assertNotIn("1 days", card(one))
        self.assertNotIn("logs)", card(one))
        self.assertIn("Target: Every 4 days", card(fractional))
        self.assertIn("Usually every 3.5 days", card(fractional))
        self.assertIn("3 recorded", card(fractional))
        self.assertIn("Target: Every 45 days", card(long_running))
        self.assertIn("Usually every 45 days", card(long_running))
        self.assertIn("3 recorded", card(long_running))
        self.assertIn("1 recorded", card(one_date))
        self.assertNotIn("Not enough history", card(one_date))
        self.assertNotIn("(1 dates)", card(one_date))
        self.assertIn("2 recorded", card(two_dates))
        self.assertNotIn("Not enough history", card(two_dates))
        self.assertIn("No target interval", card(zero))
        self.assertNotIn("Not enough history", card(zero))
        self.assertNotIn("No target set", card(zero))
        self.assertNotIn("Not enough history", html)
        self.assertNotIn("Not enough history", card(zero).replace("Not logged yet", ""))
        self.assertNotIn("1 days", html)

        detail = self.client.get(reverse("task_detail", args=[one.pk]))
        detail_html = detail.content.decode()
        self.assertIn('<p class="stat-value task-cadence">Every 1 day</p>', detail_html)
        self.assertIn(
            '<p class="stat-value task-interval">Every day</p>', detail_html
        )
        self.assertIn("<span>Usually every 1 day</span>", detail_html)
        self.assertIn("<span>Target: Every day</span>", detail_html)
        self.assertNotIn("Every 1 days", detail_html)
        self.assertNotIn("Usually every 1 days", detail_html)
        self.assertNotIn("Target: Every 1 days", detail_html)
        strip = detail.context["rhythm_strip"]
        self.assertEqual(strip["median_display"], "1 day")
        self.assertEqual(strip["target_interval_display"], "1 day")
        self.assertIn("target: Every day", strip["accessible_summary"])
        self.assertNotIn("target: Every 1 days", strip["accessible_summary"])
        self.assertNotIn("median 1 days", strip["accessible_summary"])

        fractional_detail = self.client.get(
            reverse("task_detail", args=[fractional.pk])
        )
        fractional_html = fractional_detail.content.decode()
        self.assertIn(
            '<p class="stat-value task-cadence">Every 3.5 days</p>', fractional_html
        )
        self.assertIn(
            '<p class="stat-value task-interval">Every 4 days</p>', fractional_html
        )
        self.assertIn("<span>Usually every 3.5 days</span>", fractional_html)
        self.assertIn("<span>Target: Every 4 days</span>", fractional_html)
        self.assertEqual(
            fractional_detail.context["rhythm_strip"]["target_interval_display"],
            "4 days",
        )

        long_detail = self.client.get(
            reverse("task_detail", args=[long_running.pk])
        )
        self.assertEqual(
            long_detail.context["rhythm_strip"]["median_display"], "45 days"
        )

        summary_task = self._task("Summary display", target_interval_days=1)
        add_task_summary(summary_task, [])
        self.assertEqual(summary_task.observed_median_display, "")
        self.assertEqual(summary_task.target_interval_display, "1 day")
        self.assertIsNone(build_rhythm_strip(summary_task, []))

    def test_task_create_and_edit_care_task_copy_preserves_detail_edit_task(self):
        create = self.client.get(reverse("task_create")).content.decode()
        self.assertIn("<title>Add a care task · HomeCycle</title>", create)
        self.assertIn(
            '<h1 id="task-form-title">Add a care task</h1>', create
        )
        self.assertIn(
            "Add a shared record of when this care task was last done and how its next date is tracked.",
            create,
        )
        self.assertIn("Save task", create)

        task = self._task("Copy check task")
        edit = self.client.get(reverse("task_edit", args=[task.pk])).content.decode()
        self.assertIn("<title>Edit care task · HomeCycle</title>", edit)
        self.assertIn('<h1 id="task-form-title">Edit care task</h1>', edit)
        self.assertIn(
            "Update how this care task is named, scheduled, or classified.", edit
        )
        self.assertIn("Save changes", edit)

        detail = self.client.get(reverse("task_detail", args=[task.pk])).content.decode()
        self.assertIn("Edit task", detail)
        self.assertNotIn("Edit care task", detail)

    def test_card_anatomy_chips_aria_labels_disclaimer_once_and_no_notes(self):
        category = TaskCategory.resolve(self.household, "Pets", "Veterinary")
        done_next = self._task(
            "Done next",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
            category=category,
        )
        next_date = self.today + timedelta(days=45)
        Completion.objects.create(
            task=done_next,
            completed_on=self.today,
            next_date=next_date,
            note="Private note should stay on detail only",
        )
        unset_next = self._task(
            "Unset next", scheduling_mode=Task.SchedulingMode.NEXT_DATE
        )
        suggested = self._task("Suggested care", target_interval_days=3)
        for offset in (6, 3, 1):
            Completion.objects.create(
                task=suggested, completed_on=self.today - timedelta(days=offset)
            )
        never = self._task("Never no target")
        logged_no_target = self._task("Logged no target")
        Completion.objects.create(
            task=logged_no_target, completed_on=self.today - timedelta(days=1)
        )

        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertEqual(
            html.count("Suggested dates are estimates, not deadlines."),
            1,
        )
        self.assertNotIn("Private note should stay on detail only", html)

        done_card = self._card(html, done_next)
        self.assertIn("status-pill status-done-today task-status", done_card)
        self.assertIn("icon-check", done_card)
        self.assertIn("Done today", done_card)
        self.assertIn("date-chip is-scheduled task-next-date", done_card)
        self.assertIn("icon-calendar", done_card)
        self.assertIn(
            f'<time datetime="{next_date.isoformat()}">{next_date.strftime("%b %-d, %Y")}</time>',
            done_card,
        )
        self.assertIn('aria-label="Log another date for Done next"', done_card)
        self.assertIn('aria-label="View history for Done next"', done_card)
        self.assertNotIn("button-primary", done_card)

        unset_card = self._card(html, unset_next)
        self.assertIn("date-chip is-unset task-next-date", unset_card)
        self.assertIn("No next date set", unset_card)
        self.assertNotIn("Suggested", unset_card)
        self.assertIn('aria-label="Log completion for Unset next"', unset_card)
        self.assertIn('aria-label="View history for Unset next"', unset_card)

        suggested_card = self._card(html, suggested)
        self.assertIn("date-chip is-suggested task-suggestion", suggested_card)
        self.assertIn("icon-clock", suggested_card)
        self.assertIn("Suggested:", suggested_card)
        self.assertIn('<span class="visually-hidden"> (estimate)</span>', suggested_card)
        self.assertIn("Target: Every 3 days", suggested_card)
        self.assertIn("Usually every 2.5 days", suggested_card)
        self.assertIn("3 recorded", suggested_card)
        self.assertIn('class="quick-log-form"', suggested_card)
        for hidden in (
            f'name="completed_on" value="{self.today.isoformat()}"',
            f'name="attributed_to" value="{self.user.pk}"',
            'name="log_today" value="1"',
            'name="next" value="/"',
            'name="csrfmiddlewaretoken"',
        ):
            self.assertIn(hidden, suggested_card)
        self.assertIn('aria-label="Log done today for Suggested care"', suggested_card)
        self.assertIn('aria-label="Log another date for Suggested care"', suggested_card)
        self.assertIn('aria-label="View history for Suggested care"', suggested_card)

        never_card = self._card(html, never)
        self.assertNotIn("date-chip", never_card)
        self.assertIn("Not logged yet", never_card)
        self.assertIn("No target interval", never_card)
        self.assertNotIn("Not enough history", never_card)
        self.assertIn('class="quick-log-form"', never_card)
        self.assertIn('aria-label="Log done today for Never no target"', never_card)
        self.assertIn('aria-label="Log another date for Never no target"', never_card)
        self.assertIn('aria-label="View history for Never no target"', never_card)

        logged_card = self._card(html, logged_no_target)
        self.assertNotIn("date-chip", logged_card)

        self.assertIsNone(
            re.search(
                r'aria-label="(?:Log done today|Log another date|View history|Log completion)"',
                html,
            )
        )
        ids = re.findall(r'\sid="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)))

        self.client.post(reverse("task_archive", args=[done_next.pk]))
        archived_response = self.client.get(reverse("schedule"))
        self.assertNotIn(done_next.pk, [task.pk for task in archived_response.context["done_today_tasks"]])
        self.assertNotIn(f'id="task-title-{done_next.pk}"', archived_response.content.decode())

        self.client.post(reverse("task_restore", args=[done_next.pk]))
        restored_response = self.client.get(reverse("schedule"))
        self.assertIn(done_next.pk, [task.pk for task in restored_response.context["done_today_tasks"]])
        restored_card = self._card(restored_response.content.decode(), done_next)
        self.assertIn("date-chip is-scheduled task-next-date", restored_card)
        self.assertIn(
            f'<time datetime="{next_date.isoformat()}">', restored_card
        )


    def test_rhythm_line_separators_stay_inside_cadence_with_glued_spaces(self):
        next_task = self._task(
            "Change the bed linen",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        for offset in (12, 6, 0):
            Completion.objects.create(
                task=next_task,
                completed_on=self.today - timedelta(days=offset),
            )
        count_task = self._task("Single log care", target_interval_days=7)
        Completion.objects.create(
            task=count_task, completed_on=self.today - timedelta(days=1)
        )

        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        rhythms = re.findall(r'<p class="task-rhythm-line">(.*?)</p>', html, re.S)
        self.assertEqual(len(rhythms), 2)

        for rhythm in rhythms:
            self.assertNotRegex(rhythm, r'^\s*<span class="meta-sep"')
            self.assertNotRegex(rhythm, r"</span>\s*<span class=\"meta-sep\"")
            separators = list(
                re.finditer(r'<span class="meta-sep"[^>]*>·</span>', rhythm)
            )
            self.assertTrue(separators, rhythm)
            for separator in separators:
                prefix = rhythm[: separator.start()]
                self.assertTrue(
                    prefix.endswith('<span class="task-cadence">')
                    or prefix.endswith("&nbsp;"),
                    rhythm,
                )
                self.assertTrue(rhythm[separator.end() :].startswith("&nbsp;"), rhythm)
            self.assertEqual(
                rhythm.count('class="meta-sep"'),
                rhythm.count('<span class="meta-sep" aria-hidden="true">·</span>'),
            )
        self.assertEqual(html.count('<span class="task-cadence">'), 2)

        next_card = self._card(html, next_task)
        self.assertIn("Usually every 6 days", next_card)
        self.assertIn("3 recorded", next_card)
        self.assertIn(
            '<span class="meta-sep" aria-hidden="true">·</span>&nbsp;Usually every',
            next_card,
        )
        count_card = self._card(html, count_task)
        self.assertIn("1 recorded", count_card)
        self.assertIn(
            '<span class="meta-sep" aria-hidden="true">·</span>&nbsp;1 recorded',
            count_card,
        )


class TopLevelHeaderDeDuplicationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="header-dedup-user",
            password="Header-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.today = timezone.localdate()
        self.client.force_login(self.user)

    def test_schedule_context_header_overview_and_single_disclaimer(self):
        empty = self.client.get(reverse("schedule")).content.decode()
        self.assertIn(
            '<h1 id="home-title" class="visually-hidden">Care tasks</h1>',
            empty,
        )
        self.assertIn(
            f'<p class="context-title"><time datetime="{self.today.isoformat()}">',
            empty,
        )
        self.assertNotIn("context-summary", empty)
        self.assertNotIn("Suggested dates are estimates, not deadlines.", empty)

        first = Task.objects.create(
            household=self.household,
            name="First care",
            target_interval_days=7,
        )
        second = Task.objects.create(
            household=self.household,
            name="Second care",
            target_interval_days=3,
        )
        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertIn('<p class="context-summary">2 tasks up next</p>', html)
        self.assertNotIn("Suggested dates are estimates, not deadlines.", html)
        self.assertEqual(response.content.decode().count('class="task-list"'), 1)

        Completion.objects.create(
            task=first, completed_on=self.today - timedelta(days=2)
        )
        suggested = self.client.get(reverse("schedule")).content.decode()
        self.assertIn('<p class="context-summary">2 tasks up next</p>', suggested)
        self.assertEqual(
            suggested.count("Suggested dates are estimates, not deadlines."), 1
        )
        self.assertIn('<div class="task-list">', suggested)

        Completion.objects.create(task=first, completed_on=self.today)
        mixed = self.client.get(reverse("schedule")).content.decode()
        self.assertIn(
            '<p class="context-summary">1 done today · 1 up next</p>', mixed
        )
        self.assertEqual(mixed.count('class="task-list"'), 2)
        self.assertEqual(
            mixed.count("Suggested dates are estimates, not deadlines."), 1
        )

        Completion.objects.create(task=second, completed_on=self.today)
        all_done = self.client.get(reverse("schedule")).content.decode()
        self.assertIn(
            '<p class="context-summary">All 2 done today</p>', all_done
        )

    def test_calendar_members_archived_context_headers(self):
        task = Task.objects.create(
            household=self.household,
            name="Context care",
            target_interval_days=7,
        )
        Completion.objects.create(
            task=task, completed_on=self.today - timedelta(days=2)
        )
        calendar = self.client.get(reverse("calendar"))
        html = calendar.content.decode()
        self.assertIn(
            '<h1 id="calendar-title" class="visually-hidden">Calendar</h1>',
            html,
        )
        header = html.split('class="page-context-header"', 1)[1].split(
            "</section>", 1
        )[0]
        self.assertIn('<p class="context-title">Schedule &amp; history</p>', header)
        self.assertIn(
            "Completed, scheduled, and suggested dates. Suggested dates are estimates, not deadlines.",
            header,
        )
        self.assertIn(">Add a task</a>", header)
        self.assertEqual(
            html.count("Suggested dates are estimates, not deadlines."), 1
        )
        self.assertIn(
            "Estimates from last completion and target rhythm, plus recorded next dates.",
            html,
        )
        self.assertNotIn(
            "Recorded next dates and target-interval suggestions (estimates, not deadlines).",
            html,
        )
        self.assertNotIn("+ Add task", html)

        member = self.client.get(reverse("household_members")).content.decode()
        self.assertIn(
            '<h1 id="members-title" class="visually-hidden">Household members</h1>',
            member,
        )
        member_header = member.split('class="page-context-header"', 1)[1].split(
            "</section>", 1
        )[0]
        self.assertIn(
            '<p class="context-title">1 household member</p>', member_header
        )
        self.assertNotIn("active invitation link", member_header)
        self.assertIn(
            "Everyone shares the same care tasks and completion history.",
            member_header,
        )
        self.assertIn(reverse("invitation_create"), member_header)
        self.assertIn("Create invitation link", member_header)
        self.assertNotIn(
            "Create invitation link",
            member.split('class="member-section"', 1)[1].split("</section>", 1)[0],
        )

        other = User.objects.create_user(
            username="header-dedup-second",
            password="Header-pass-42!",
        )
        Membership.objects.create(user=other, household=self.household)
        Invitation.objects.create(
            household=self.household,
            created_by=self.user,
            token_digest=hashlib.sha256(b"active-header-token").hexdigest(),
            expires_at=timezone.now() + timedelta(days=7),
        )
        member_two = self.client.get(reverse("household_members")).content.decode()
        member_header_two = member_two.split(
            'class="page-context-header"', 1
        )[1].split("</section>", 1)[0]
        self.assertIn(
            '<p class="context-title">2 household members</p>', member_header_two
        )
        self.assertIn(
            '<p class="context-summary">1 active invitation link</p>',
            member_header_two,
        )

        self.client.post(reverse("task_archive", args=[task.pk]))
        archived = self.client.get(reverse("archived_tasks")).content.decode()
        self.assertNotIn('class="eyebrow"', archived)
        self.assertIn('<nav class="detail-back-nav" aria-label="Back navigation">', archived)
        self.assertIn("Back to care tasks", archived)
        self.assertIn('<h1 id="archive-title">Archived tasks</h1>', archived)

    def test_brand_partial_renders_across_public_and_error_surfaces(self):
        self.client.logout()
        offline = self.client.get(reverse("offline"))
        offline_html = offline.content.decode()
        self.assertIn('aria-label="HomeCycle home"', offline_html)
        self.assertIn('class="brand-mark"', offline_html)
        self.assertIn('translate="no">HomeCycle</span>', offline_html)
        self.assertNotIn("csrfmiddlewaretoken", offline_html)
        self.assertNotIn("Cookie", offline.get("Vary", ""))
        self.assertIn('<meta name="theme-color" content="#f5f4ef">', offline_html)

        self.client.force_login(self.user)
        schedule = self.client.get(reverse("schedule")).content.decode()
        self.assertIn('aria-label="HomeCycle home"', schedule)
        self.assertIn('class="brand-mark"', schedule)

        memberless = User.objects.create_user(
            username="brand-no-household",
            password="Brand-pass-42!",
        )
        self.client.force_login(memberless)
        no_household = self.client.get(reverse("schedule"))
        self.assertEqual(no_household.status_code, 403)
        no_household_html = no_household.content.decode()
        self.assertIn('aria-label="HomeCycle home"', no_household_html)
        self.assertIn('class="brand-mark"', no_household_html)
        self.assertIn('<meta name="theme-color" content="#f5f4ef">', no_household_html)

    def test_design_decisions_register_includes_dd017_and_dd018(self):
        decisions = (
            Path(__file__).resolve().parents[2] / "DESIGN_DECISIONS.md"
        ).read_text(encoding="utf-8")
        self.assertIn("`DD-017`", decisions)
        self.assertIn("`DD-018`", decisions)
        self.assertIn("`DD-019`", decisions)
        self.assertIn("`DD-020`", decisions)
        self.assertIn("Superseded by DD-017", decisions)
        self.assertIn("amended by DD-018", decisions)


class AppearanceSettingsAndDarkThemeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="appearance-member",
            password="Appearance-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.client.force_login(self.user)

    def test_settings_route_auth_household_boundary_and_methods(self):
        self.client.logout()
        response = self.client.get(reverse("settings"))
        self.assertRedirects(
            response,
            f"{reverse('login')}?next={quote(reverse('settings'), safe='')}",
            fetch_redirect_response=False,
        )

        memberless = User.objects.create_user(
            username="appearance-no-household",
            password="No-household-pass-42!",
        )
        self.client.force_login(memberless)
        forbidden = self.client.get(reverse("settings"))
        self.assertEqual(forbidden.status_code, 403)
        self.assertContains(forbidden, "No household access", status_code=403)
        self.assertContains(
            forbidden,
            "<script src=\"/static/households/theme.js\"></script>",
            status_code=403,
        )

        self.client.force_login(self.user)
        ok = self.client.get(reverse("settings"))
        self.assertEqual(ok.status_code, 200)
        self.assertContains(ok, "<title>Settings · HomeCycle</title>")

        post = self.client.post(reverse("settings"))
        self.assertEqual(post.status_code, 405)
        for method in (self.client.put, self.client.delete):
            self.assertEqual(method(reverse("settings")).status_code, 405)

    def test_settings_navigation_order_and_current_state(self):
        response = self.client.get(reverse("settings"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for nav_class in ("primary-nav", "mobile-nav"):
            with self.subTest(nav=nav_class):
                block = html.split(f'class="{nav_class}"', 1)[1].split(
                    "</nav>", 1
                )[0]
                labels = re.findall(r">([^<]+)</a>", block)
                self.assertEqual(
                    labels, ["Care tasks", "Calendar", "Members", "Settings"]
                )
                self.assertIn(
                    '<a href="/members/" aria-label="Household members">Members</a>',
                    block,
                )
                self.assertIn(
                    '<a href="/settings/" aria-current="page">Settings</a>',
                    block,
                )
        schedule_html = self.client.get(reverse("schedule")).content.decode()
        self.assertIn('<a href="/settings/">Settings</a>', schedule_html)
        self.assertNotIn(
            '<a href="/settings/" aria-current="page">Settings</a>',
            schedule_html,
        )
        self.assertIn('class="primary-nav"', schedule_html)
        self.assertIn('class="mobile-nav"', schedule_html)

    def test_settings_page_markup_accessibility_and_no_inline(self):
        response = self.client.get(reverse("settings"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for snippet in (
            '<h1 id="settings-title" class="visually-hidden">Settings</h1>',
            '<section class="page-context-header" aria-labelledby="settings-title">',
            '<p class="context-title">Device preferences</p>',
            '<p class="context-note">Saved on this browser and device. Other household members keep their own setting.</p>',
            '<section class="settings-section" aria-labelledby="appearance-title" data-theme-settings>',
            '<h2 id="appearance-title">Appearance</h2>',
            '<p class="settings-intro" id="appearance-help">Choose how HomeCycle looks on this device.</p>',
            '<fieldset class="field field-fieldset">',
            '<legend class="visually-hidden">Appearance mode</legend>',
            'role="radiogroup" aria-labelledby="appearance-title" aria-describedby="appearance-help"',
            '<label class="radio-option radio-option-rich" for="appearance-light">',
            '<input id="appearance-light" type="radio" name="appearance" value="light">',
            '<span class="radio-option-title">Light</span>',
            '<span class="radio-option-desc">Warm bone &amp; forest</span>',
            '<label class="radio-option radio-option-rich" for="appearance-dark">',
            '<input id="appearance-dark" type="radio" name="appearance" value="dark">',
            '<span class="radio-option-title">Dark</span>',
            '<span class="radio-option-desc">Low-light forest/charcoal</span>',
            '<label class="radio-option radio-option-rich" for="appearance-system">',
            '<input id="appearance-system" type="radio" name="appearance" value="system" checked>',
            '<span class="radio-option-title">System</span>',
            '<span class="radio-option-desc">Match device</span>',
            '<p class="settings-status" role="status" aria-live="polite" data-theme-status>Following your device setting.</p>',
            "<noscript><p class=\"settings-noscript\">JavaScript is off. HomeCycle follows your device's light or dark setting automatically.</p></noscript>",
        ):
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, html)
        self.assertEqual(html.count('class="radio-option-check"'), 3)
        self.assertEqual(html.count('name="appearance"'), 3)
        self.assertEqual(len(re.findall(r"<h1\b", html)), 1)
        self.assertEqual(len(re.findall(r"<h2\b", html)), 1)
        self.assertLess(html.index("<h1 "), html.index("<h2 "))
        self.assertNotIn("style=", html)
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", html))
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html))

    def test_theme_js_contract_and_head_order(self):
        static_dir = Path(__file__).resolve().parents[2] / "static" / "households"
        theme_path = static_dir / "theme.js"
        self.assertTrue(theme_path.is_file())
        self.assertFalse((static_dir / "theme-init.js").exists())
        theme_js = theme_path.read_text(encoding="utf-8")
        for snippet in (
            'const STORAGE_KEY = "homecycle_theme_v1";',
            'const VALID = new Set(["light", "dark", "system"]);',
            'const THEME_COLORS = { light: "#f5f4ef", dark: "#121816" };',
            'window.matchMedia("(prefers-color-scheme: dark)")',
            'document.documentElement.setAttribute("data-theme", effective);',
            'document.documentElement.setAttribute("data-theme-preference", pref);',
            "effective === \"dark\"",
            "THEME_COLORS.dark",
            "THEME_COLORS.light",
            'window.localStorage.getItem(STORAGE_KEY)',
            'window.localStorage.setItem(STORAGE_KEY, pref)',
            "const pref = normalize(raw);",
            "memoryPreference = pref;",
            "event.storageArea && event.storageArea !== window.localStorage",
            "memoryPreference = normalize(event.newValue);",
            "apply(memoryPreference);",
            'window.addEventListener("storage"',
            "return () => {",
            "window.HomeCycleTheme = {",
            "STORAGE_KEY,",
            "THEME_COLORS,",
            "getPreference,",
            "setPreference,",
            "getEffectiveTheme,",
            "apply,",
            "subscribe,",
            "try {",
            "catch (error)",
            "apply();",
        ):
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, theme_js)
        self.assertNotIn("VALID[", theme_js)
        self.assertNotIn("THEME_COLORS[effective]", theme_js)
        self.assertNotIn("DOMContentLoaded", theme_js)
        self.assertNotIn("unsafe", theme_js)

        templates_dir = (
            Path(__file__).resolve().parents[1] / "templates" / "households"
        )
        for name in ("base.html", "no_household.html", "offline.html"):
            markup = (templates_dir / name).read_text(encoding="utf-8")
            with self.subTest(template=name):
                self.assertIn(
                    "<script src=\"{% static 'households/theme.js' %}\"></script>",
                    markup,
                )
                self.assertNotIn("theme-init.js", markup)
        for template in sorted(templates_dir.glob("*.html")):
            markup = template.read_text(encoding="utf-8")
            with self.subTest(template=template.name):
                self.assertNotIn("theme-init.js", markup)
                self.assertNotIn("style=", markup)
                self.assertIsNone(
                    re.search(r"<script(?![^>]*\bsrc=)", markup), template.name
                )
                self.assertIsNone(
                    re.search(r"\son[a-z]+\s*=", markup), template.name
                )

    def test_app_js_theme_binding_single_owner_and_static_discovery(self):
        from django.contrib.staticfiles import finders

        self.assertIsNotNone(finders.find("households/theme.js"))
        static_dir = Path(__file__).resolve().parents[2] / "static" / "households"
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")
        for snippet in (
            'document.querySelector("[data-theme-settings]")',
            "window.HomeCycleTheme",
            "Following your device setting (currently Dark).",
            "Following your device setting (currently Light).",
            "Showing Light appearance on this device.",
            "Showing Dark appearance on this device.",
            "theme.setPreference(event.target.value)",
            "theme.subscribe(syncSettingsUI)",
            "themeSettings.addEventListener(\"change\"",
            'input[name="appearance"][value="${preference}"]',
            "status.textContent = renderStatus(preference, effective);",
        ):
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, app_js)
        self.assertEqual(app_js.count("[data-theme-settings]"), 1)
        self.assertEqual(
            app_js.count('themeSettings.addEventListener("change"'), 1
        )
        self.assertNotIn("prefers-color-scheme", app_js)
        self.assertNotIn('matchMedia("(prefers-color-scheme: dark)")', app_js)
        self.assertNotIn("HomeCycleTheme.setPreference", app_js)


class TargetRhythmDisplayAndCalendarTests(TestCase):
    TODAY = date(2026, 3, 10)

    def setUp(self):
        self.user = User.objects.create_user(
            username="rhythm-display-user",
            password="Rhythm-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.client.force_login(self.user)

    def _task(self, name, **overrides):
        values = {"household": self.household, "name": name}
        values.update(overrides)
        return Task.objects.create(**values)

    def _completion(self, task, day, **overrides):
        return Completion.objects.create(
            task=task, completed_on=day, **overrides
        )

    def test_schedule_cards_and_sort_use_weekly_monthly_and_custom_suggestions(self):
        weekly_single = self._task(
            "Weekly single",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="1",
        )
        self._completion(weekly_single, date(2026, 3, 9))
        weekly_multi = self._task(
            "Weekly multi",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="1,3,5",
        )
        self._completion(weekly_multi, date(2026, 3, 9))
        monthly_day = self._task(
            "Monthly day",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_day=15,
        )
        self._completion(monthly_day, date(2026, 3, 9))
        monthly_last = self._task(
            "Monthly last",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_last_day=True,
        )
        self._completion(monthly_last, date(2026, 3, 5))
        daily = self._task(
            "Daily care",
            target_rhythm=Task.TargetRhythm.DAILY,
        )
        self._completion(daily, date(2026, 3, 9))
        custom = self._task(
            "Custom care",
            target_rhythm=Task.TargetRhythm.EVERY_N_DAYS,
            target_interval_days=10,
        )
        self._completion(custom, date(2026, 3, 5))
        no_target = self._task("No target care")
        self._completion(no_target, date(2026, 3, 9))
        never = self._task("Never logged")

        with patch("households.views.timezone.localdate", return_value=self.TODAY):
            response = self.client.get(reverse("schedule"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        remaining = response.context["remaining_tasks"]
        self.assertEqual(
            [task.name for task in remaining],
            [
                "Never logged",
                "Daily care",
                "Weekly multi",
                "Custom care",
                "Monthly day",
                "Weekly single",
                "Monthly last",
                "No target care",
            ],
        )

        def card(task):
            return html.split(f'id="task-title-{task.pk}"', 1)[1].split(
                "</article>", 1
            )[0]

        self.assertIn("Target: Every day", card(daily))
        self.assertIn("Target: Every Monday", card(weekly_single))
        self.assertIn(
            "Target: Weekly on Mon, Wed, Fri", card(weekly_multi)
        )
        self.assertIn("Target: Monthly on the 15th", card(monthly_day))
        self.assertIn("Target: Monthly on last day", card(monthly_last))
        self.assertIn("Target: Every 10 days", card(custom))
        self.assertIn("No target interval", card(no_target))
        self.assertIn("Suggested: <time", card(weekly_multi))
        self.assertIn('datetime="2026-03-11"', card(weekly_multi))
        self.assertIn('datetime="2026-03-15"', card(monthly_day))
        self.assertIn('datetime="2026-03-31"', card(monthly_last))
        self.assertIn('datetime="2026-03-10"', card(daily))
        self.assertIn('datetime="2026-03-15"', card(custom))
        self.assertNotIn("date-chip is-suggested", card(no_target))
        self.assertNotIn("date-chip is-suggested", card(never))
        self.assertIn(
            "Suggested dates are estimates, not deadlines.", html
        )
        self.assertEqual(
            html.count("Suggested dates are estimates, not deadlines."), 1
        )

    def test_task_detail_copy_rhythm_strip_and_cadence_columns(self):
        weekly = self._task(
            "Weekly care",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="1,3,5",
        )
        for day in (date(2026, 2, 23), date(2026, 2, 27), date(2026, 3, 2), date(2026, 3, 9)):
            self._completion(weekly, day)
        monthly = self._task(
            "Monthly last care",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_last_day=True,
        )
        for day in (date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 5)):
            self._completion(monthly, day)
        daily = self._task(
            "Daily care",
            target_rhythm=Task.TargetRhythm.DAILY,
        )
        for day in (date(2026, 3, 5), date(2026, 3, 7), date(2026, 3, 9)):
            self._completion(daily, day)
        custom = self._task(
            "Custom care",
            target_rhythm=Task.TargetRhythm.EVERY_N_DAYS,
            target_interval_days=7,
        )
        for day in (date(2026, 2, 24), date(2026, 3, 3), date(2026, 3, 9)):
            self._completion(custom, day)
        no_target = self._task("No target care")
        self._completion(no_target, date(2026, 3, 9))
        unlogged = self._task(
            "Unlogged daily",
            target_rhythm=Task.TargetRhythm.DAILY,
        )

        with patch("households.views.timezone.localdate", return_value=self.TODAY):
            weekly_response = self.client.get(
                reverse("task_detail", args=[weekly.pk])
            )
            monthly_response = self.client.get(
                reverse("task_detail", args=[monthly.pk])
            )
            daily_response = self.client.get(
                reverse("task_detail", args=[daily.pk])
            )
            custom_response = self.client.get(
                reverse("task_detail", args=[custom.pk])
            )
            no_target_response = self.client.get(
                reverse("task_detail", args=[no_target.pk])
            )
            unlogged_response = self.client.get(
                reverse("task_detail", args=[unlogged.pk])
            )

        weekly_html = weekly_response.content.decode()
        weekly_strip = weekly_response.context["rhythm_strip"]
        self.assertIn('<p class="stat-value task-interval">Weekly on Mon, Wed, Fri</p>', weekly_html)
        self.assertIn("Suggested next date", weekly_html)
        self.assertIn("Mar 11, 2026", weekly_html)
        self.assertIn(
            "Suggested dates are estimates from last completion and target rhythm, not deadlines.",
            weekly_html,
        )
        self.assertIn("<span>Target: Weekly on Mon, Wed, Fri</span>", weekly_html)
        self.assertTrue(weekly_strip["has_target"])
        self.assertFalse(weekly_strip["has_fixed_interval_comparison"])
        self.assertEqual(
            weekly_strip["target_rhythm_label"],
            "Weekly on Mon, Wed, Fri",
        )
        self.assertIsNone(weekly_strip["target_interval_days"])
        self.assertEqual(weekly_strip["target_interval_display"], "")
        self.assertIn(
            "; target: Weekly on Mon, Wed, Fri)",
            weekly_strip["accessible_summary"],
        )
        self.assertNotIn("target every", weekly_strip["accessible_summary"])
        self.assertNotIn("Compared to target", weekly_html)
        self.assertIn('class="rhythm-section"', weekly_html)
        self.assertEqual(
            [node["kind"] for node in weekly_strip["nodes"]],
            ["recorded", "recorded", "recorded", "recorded", "suggested"],
        )
        for node in weekly_strip["nodes"]:
            self.assertEqual(node["target_comparison"], "")

        monthly_html = monthly_response.content.decode()
        monthly_strip = monthly_response.context["rhythm_strip"]
        self.assertIn(
            '<p class="stat-value task-interval">Monthly on last day</p>',
            monthly_html,
        )
        self.assertIn("<span>Target: Monthly on last day</span>", monthly_html)
        self.assertFalse(monthly_strip["has_fixed_interval_comparison"])
        self.assertIn("; target: Monthly on last day)", monthly_strip["accessible_summary"])
        self.assertNotIn("Compared to target", monthly_html)

        daily_html = daily_response.content.decode()
        daily_strip = daily_response.context["rhythm_strip"]
        self.assertIn('<p class="stat-value task-interval">Every day</p>', daily_html)
        self.assertIn("<span>Target: Every day</span>", daily_html)
        self.assertTrue(daily_strip["has_fixed_interval_comparison"])
        self.assertEqual(daily_strip["target_interval_days"], 1)
        self.assertEqual(daily_strip["target_interval_display"], "1 day")
        self.assertIn("; target: Every day)", daily_strip["accessible_summary"])
        self.assertIn("Compared to target", daily_html)

        custom_html = custom_response.content.decode()
        custom_strip = custom_response.context["rhythm_strip"]
        self.assertIn('<p class="stat-value task-interval">Every 7 days</p>', custom_html)
        self.assertIn("<span>Target: Every 7 days</span>", custom_html)
        self.assertTrue(custom_strip["has_fixed_interval_comparison"])
        self.assertEqual(custom_strip["target_interval_display"], "7 days")
        self.assertIn("Compared to target", custom_html)

        no_target_html = no_target_response.content.decode()
        no_target_strip = no_target_response.context["rhythm_strip"]
        self.assertIn("No target interval", no_target_html)
        self.assertNotIn("Compared to target", no_target_html)
        self.assertIsNone(no_target_strip)
        self.assertIn("No next date set", no_target_html)
        self.assertNotIn("summary-footnote", no_target_html)

        unlogged_html = unlogged_response.content.decode()
        self.assertIn("Appears after first completion", unlogged_html)
        self.assertIn("Every day", unlogged_html)
        self.assertNotIn("summary-footnote", unlogged_html)

    def test_calendar_upcoming_undated_jump_and_archived_with_rhythms(self):
        weekly = self._task(
            "Weekly calendar",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="3",
        )
        self._completion(weekly, date(2026, 3, 9))
        monthly = self._task(
            "Monthly calendar",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_day=15,
        )
        self._completion(monthly, date(2026, 3, 10))
        monthly_last = self._task(
            "Monthly last calendar",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_last_day=True,
        )
        self._completion(monthly_last, date(2026, 3, 5))
        no_target = self._task("Undated rhythm task")
        self._completion(no_target, date(2026, 3, 9), note="Weekly note")
        archived = self._task(
            "Archived weekly",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="3",
            archived_at=timezone.now(),
        )
        self._completion(archived, date(2026, 3, 9))
        scheduled = self._task(
            "Scheduled next",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        self._completion(
            scheduled,
            date(2026, 3, 8),
            next_date=date(2026, 3, 12),
        )

        with patch("households.views.timezone.localdate", return_value=self.TODAY):
            response = self.client.get(reverse("calendar"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(
            "Estimates from last completion and target rhythm, plus recorded next dates.",
            html,
        )
        self.assertIn('class="next-dates-note"', html)
        self.assertEqual(
            html.count("Suggested dates are estimates, not deadlines."), 1
        )
        grid = html.split('class="calendar-grid-wrap"', 1)[1].split(
            'class="calendar-agenda"', 1
        )[0]
        self.assertIn('data-date="2026-03-11"', grid)
        self.assertIn("Weekly calendar", grid)
        self.assertIn('data-date="2026-03-15"', grid)
        self.assertIn("Monthly calendar", grid)
        self.assertIn('data-date="2026-03-31"', grid)
        self.assertIn("Monthly last calendar", grid)
        self.assertIn('data-date="2026-03-12"', grid)
        self.assertIn("Scheduled next", grid)
        self.assertIn("is-scheduled", grid)
        self.assertIn("is-archived", html)
        self.assertIn(f'href="/tasks/{archived.pk}/', grid)  # recorded completion remains
        archived_suggestion_cell = grid.split('data-date="2026-03-18"', 1)[1].split(
            "</td>", 1
        )[0]
        self.assertNotIn("Archived weekly", archived_suggestion_cell)  # archived suggestion suppressed
        suggested_blocks = re.findall(
            r'<li class="calendar-entry is-suggested">.*?</li>', grid, re.S
        )
        self.assertTrue(suggested_blocks)
        self.assertFalse(
            any(
                f'href="/tasks/{archived.pk}/' in block
                for block in suggested_blocks
            )
        )

        context = response.context
        self.assertIn(
            no_target,
            [task for task in context["undated_tasks"]],
        )
        self.assertNotIn(
            archived,
            [task for task in context["undated_tasks"]],
        )
        upcoming = context["next_dates"]
        upcoming_tasks = {
            entry["task"].pk: entry["kind"]
            for day in upcoming
            for entry in day["entries"]
        }
        self.assertEqual(upcoming_tasks.get(weekly.pk), "suggested")
        self.assertEqual(upcoming_tasks.get(monthly.pk), "suggested")
        self.assertEqual(upcoming_tasks.get(scheduled.pk), "scheduled")
        self.assertNotIn(archived.pk, upcoming_tasks)
        self.assertEqual(
            [day["date"] for day in upcoming],
            sorted(day["date"] for day in upcoming),
        )

        with patch("households.views.timezone.localdate", return_value=self.TODAY):
            jump_response = self.client.get(
                reverse("calendar"), {"month": "2026-01"}
            )
        self.assertIsNotNone(jump_response.context["jump_month"])
        self.assertEqual(
            jump_response.context["jump_month"], date(2026, 3, 1)
        )
        self.assertIn("month=2026-03", jump_response.context["jump_url"])

        with patch("households.views.timezone.localdate", return_value=self.TODAY):
            archived_response = self.client.get(
                reverse("task_detail", args=[archived.pk])
            )
        archived_html = archived_response.content.decode()
        self.assertIn("Archived task", archived_html)
        self.assertIn("Status", archived_html)
        self.assertIn("No upcoming dates", archived_html)
        self.assertNotIn("Suggested next date", archived_html)
        self.assertNotIn("summary-footnote", archived_html)

    def test_next_date_and_note_interactions_preserved_with_weekly_rhythm(self):
        task = self._task(
            "Weekly notes",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="2",
        )
        completion = self._completion(
            task,
            date(2026, 3, 10),
            next_date=date(2026, 3, 17),
            note="Keep note text",
        )
        with patch("households.views.timezone.localdate", return_value=self.TODAY):
            response = self.client.get(reverse("task_detail", args=[task.pk]))
        html = response.content.decode()
        self.assertIn("Keep note text", html)
        self.assertIn("Recorded next date:", html)
        self.assertIn("Mar 17, 2026", html)
        self.assertIn("Suggested next date", html)
        self.assertIn("Mar 17, 2026", html)
        self.assertEqual(completion.note, "Keep note text")
        schedule = self.client.get(reverse("schedule")).content.decode()
        self.assertIn("Target: Every Tuesday", schedule)
        self.assertNotIn("Next date set each time", schedule)


class TargetRhythmFormMarkupAndPostTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="rhythm-form-user",
            password="Rhythm-form-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.client.force_login(self.user)

    def _post(self, **overrides):
        data = {
            "name": "Form rhythm",
            "scheduling_mode": Task.SchedulingMode.INTERVAL,
            "target_rhythm": Task.TargetRhythm.DAILY,
            "category_label": "",
            "subcategory_label": "",
        }
        data.update(overrides)
        return data

    def test_form_markup_weekday_chips_and_progressive_hooks(self):
        html = self.client.get(reverse("task_create")).content.decode()
        self.assertEqual(html.count('class="radio-option radio-option-rich"'), 5)
        self.assertEqual(html.count('class="radio-option-check"'), 5)
        self.assertEqual(html.count('name="target_rhythm"'), 5)
        for day_number, full_name, short_name in (
            (1, "Monday", "Mon"),
            (2, "Tuesday", "Tue"),
            (3, "Wednesday", "Wed"),
            (4, "Thursday", "Thu"),
            (5, "Friday", "Fri"),
            (6, "Saturday", "Sat"),
            (7, "Sunday", "Sun"),
        ):
            with self.subTest(day=full_name):
                self.assertIn(
                    f'name="rhythm_weekdays" value="{day_number}"', html
                )
                self.assertIn(
                    f'<span aria-hidden="true">{short_name}</span><span class="visually-hidden">{full_name}</span>',
                    html,
                )
        self.assertIn('class="weekday-chips" id="id_rhythm_weekdays"', html)
        self.assertIn('data-rhythm-panel="weekly"', html)
        self.assertIn('data-rhythm-panel="monthly"', html)
        self.assertIn('data-rhythm-panel="every_n_days"', html)
        self.assertEqual(html.count("data-rhythm-panel="), 3)
        self.assertIn(
            'id="id_rhythm_month_day"', html
        )
        self.assertIn(
            'name="target_interval_days"', html
        )
        self.assertIn('min="1"', html)
        self.assertIn('step="1"', html)
        self.assertIn('inputmode="numeric"', html)
        self.assertIn('class="number-unit-row"', html)
        self.assertIn('class="input-unit" aria-hidden="true">days</span>', html)
        self.assertNotIn("Target interval in days", html)
        self.assertEqual(html.count('data-interval-only-field'), 1)
        self.assertIn('<div class="rhythm-field-wrap" data-interval-only-field>', html)
        self.assertNotIn("style=", html)
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html))

    def test_weekly_empty_and_invalid_server_error_markup(self):
        response = self.client.post(
            reverse("task_create"),
            self._post(target_rhythm=Task.TargetRhythm.WEEKLY),
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Task.objects.exists())
        html = response.content.decode()
        self.assertIn("Choose at least one weekday.", html)
        self.assertIn('id="id_rhythm_weekdays_error"', html)
        weekday_group = html.split('class="weekday-chips"', 1)[1].split(
            ">", 1
        )[0]
        self.assertIn('aria-invalid="true"', weekday_group)
        self.assertIn('aria-describedby="id_rhythm_weekdays_error"', weekday_group)
        self.assertEqual(html.count('name="rhythm_weekdays"'), 7)

        invalid = self.client.post(
            reverse("task_create"),
            self._post(
                target_rhythm=Task.TargetRhythm.WEEKLY, rhythm_weekdays=["8"]
            ),
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertIn("rhythm_weekdays", invalid.context["form"].errors)
        self.assertNotIn("rhythm_weekdays", invalid.context["form"].cleaned_data)

    def test_monthly_and_every_n_days_server_errors_and_no_js_stale_fields(self):
        monthly = self.client.post(
            reverse("task_create"),
            self._post(target_rhythm=Task.TargetRhythm.MONTHLY),
        )
        self.assertEqual(monthly.status_code, 200)
        monthly_html = monthly.content.decode()
        self.assertIn("Choose a day of the month or last day.", monthly_html)
        self.assertIn('id="id_rhythm_month_day_error"', monthly_html)
        select_tag = monthly_html.split("<select", 1)[1].split(">", 1)[0]
        self.assertIn('aria-invalid="true"', select_tag)
        self.assertIn('aria-describedby="id_rhythm_month_day_error"', select_tag)

        every_n = self.client.post(
            reverse("task_create"),
            self._post(target_rhythm=Task.TargetRhythm.EVERY_N_DAYS),
        )
        self.assertEqual(every_n.status_code, 200)
        every_html = every_n.content.decode()
        self.assertIn(
            "Enter a whole number of days of 1 or more.", every_html
        )
        self.assertIn('id="id_target_interval_days_error"', every_html)
        number_tag = every_html.split('name="target_interval_days"', 1)[1].split(
            ">", 1
        )[0]
        self.assertIn('aria-invalid="true"', number_tag)
        self.assertIn('aria-describedby="id_target_interval_days_error"', number_tag)

        stale = self.client.post(
            reverse("task_create"),
            self._post(
                name="No JS daily stale",
                target_rhythm=Task.TargetRhythm.DAILY,
                rhythm_weekdays=["1", "3"],
                rhythm_month_day="29",
                target_interval_days="abc",
            ),
        )
        self.assertEqual(stale.status_code, 302)
        task = Task.objects.get(name="No JS daily stale")
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.DAILY)
        self.assertIsNone(task.target_interval_days)
        self.assertEqual(task.target_weekdays, "")
        self.assertIsNone(task.target_month_day)

        stale_weekly = self.client.post(
            reverse("task_create"),
            self._post(
                name="No JS weekly stale",
                target_rhythm=Task.TargetRhythm.WEEKLY,
                rhythm_weekdays=["1", "3", "3"],
                rhythm_month_day="29",
                target_interval_days="abc",
            ),
        )
        self.assertEqual(stale_weekly.status_code, 302)
        weekly = Task.objects.get(name="No JS weekly stale")
        self.assertEqual(weekly.target_weekdays, "1,3")

    def test_next_date_post_clears_rhythm_and_ignores_stale_fields(self):
        response = self.client.post(
            reverse("task_create"),
            self._post(
                name="Next stale",
                scheduling_mode=Task.SchedulingMode.NEXT_DATE,
                target_rhythm=Task.TargetRhythm.WEEKLY,
                rhythm_weekdays=["1"],
                rhythm_month_day="29",
                target_interval_days="abc",
            ),
        )
        self.assertEqual(response.status_code, 302)
        task = Task.objects.get(name="Next stale")
        self.assertEqual(task.scheduling_mode, Task.SchedulingMode.NEXT_DATE)
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.NONE)
        self.assertIsNone(task.target_interval_days)
        self.assertEqual(task.target_weekdays, "")
        self.assertIsNone(task.target_month_day)
        self.assertFalse(task.target_month_last_day)

    def test_edit_renders_prefilled_rhythm_controls(self):
        task = Task.objects.create(
            household=self.household,
            name="Edit weekly",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="1,5",
        )
        html = self.client.get(
            reverse("task_edit", args=[task.pk])
        ).content.decode()
        self.assertIn(
            'name="target_rhythm" value="weekly"', html
        )
        self.assertRegex(
            html,
            r'name="rhythm_weekdays" value="1"[^>]*checked|checked[^>]*name="rhythm_weekdays" value="1"',
        )
        self.assertRegex(
            html,
            r'name="rhythm_weekdays" value="5"[^>]*checked|checked[^>]*name="rhythm_weekdays" value="5"',
        )

        monthly = Task.objects.create(
            household=self.household,
            name="Edit monthly last",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_last_day=True,
        )
        monthly_html = self.client.get(
            reverse("task_edit", args=[monthly.pk])
        ).content.decode()
        self.assertIn('<option value="last" selected>Last day</option>', monthly_html)

    def test_app_js_runs_rhythm_sync_before_first_invalid_focus(self):
        app_js = (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "app.js"
        ).read_text(encoding="utf-8")
        self.assertLess(
            app_js.index("syncSchedulingMode();"),
            app_js.index("let firstInvalid"),
        )
        self.assertLess(
            app_js.index("syncTargetRhythm();"),
            app_js.index("let firstInvalid"),
        )
        self.assertIn("panel.hidden = !active;", app_js)
        self.assertIn("element.disabled = !active;", app_js)
        self.assertIn("intervalField.hidden = isNextDate;", app_js)
        self.assertIn("if (intervalField && intervalField.hidden) {", app_js)
        self.assertIn(
            "intervalField\n                        .querySelectorAll('input[name=\"target_rhythm\"]')",
            app_js,
        )
        self.assertNotIn(
            "syncSchedulingMode();\n        syncTargetRhythm();",
            app_js,
        )


class Phase2TargetRhythmMarkupAndCssGuardTests(TestCase):
    def test_templates_have_no_inline_script_style_or_handlers(self):
        templates_dir = (
            Path(__file__).resolve().parents[1] / "templates" / "households"
        )
        for name in ("_task_rhythm_field.html", "task_form.html", "_task_card.html", "task_detail.html", "calendar.html"):
            markup = (templates_dir / name).read_text(encoding="utf-8")
            with self.subTest(template=name):
                self.assertNotIn("style=", markup)
                self.assertNotIn("<script", markup)
                self.assertIsNone(re.search(r"\son[a-z]+\s*=", markup))
        rhythm_markup = (templates_dir / "_task_rhythm_field.html").read_text(
            encoding="utf-8"
        )
        for snippet in (
            'data-interval-only-field',
            'data-rhythm-panel="weekly"',
            'data-rhythm-panel="monthly"',
            'data-rhythm-panel="every_n_days"',
            'class="weekday-chips"',
            'class="weekday-chip-check"',
            'class="number-unit-row"',
            'class="input-unit"',
            'class="rhythm-subpanel"',
            'name="rhythm_weekdays"',
            "{{ form.rhythm_month_day }}",
            "{{ form.target_interval_days }}",
            "Suggest the next date the day after it's logged.",
            "Suggest the next chosen weekday after the last completion.",
            "Suggest the next chosen date after the last completion.",
            "Suggest the next date N days after the last completion.",
            "Track elapsed time only, without a suggested date.",
        ):
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, rhythm_markup)

    def test_rhythm_css_has_accessible_tokens_targets_and_dark_safe_rules(self):
        css = (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "app.css"
        ).read_text(encoding="utf-8")
        for selector in (
            ".rhythm-field-wrap",
            ".rhythm-fieldset",
            ".rhythm-option-item",
            ".rhythm-subpanel",
            ".subpanel-label",
            ".weekday-chips",
            ".weekday-chip",
            ".weekday-chip-check",
            ".weekday-chips[aria-invalid=\"true\"] .weekday-chip",
            ".number-unit-row",
            ".input-compact",
            ".select-compact",
            ".input-unit",
        ):
            with self.subTest(selector=selector):
                self.assertIn(selector, css)
        self.assertIn(
            ".rhythm-fieldset .weekday-chip:has(input:checked)", css
        )
        self.assertIn(
            ".rhythm-fieldset .weekday-chip:has(input:focus-visible)", css
        )
        field_legend_rule = re.search(
            r"\.field-legend\s*\{([^}]*)\}", css, re.S
        )
        self.assertIsNotNone(field_legend_rule)
        self.assertIn("padding: 0;", field_legend_rule.group(1))
        self.assertIn("margin-bottom: 0.45rem;", field_legend_rule.group(1))
        weekday_legend_rule = re.search(
            r"\.weekday-fieldset \.subpanel-label\s*\{([^}]*)\}", css, re.S
        )
        self.assertIsNotNone(weekday_legend_rule)
        self.assertIn("padding: 0;", weekday_legend_rule.group(1))
        self.assertIn("margin-bottom: 0.45rem;", weekday_legend_rule.group(1))
        radio_option_rule = re.search(
            r"\.radio-option\s*\{([^}]*)\}", css, re.S
        )
        self.assertIsNotNone(radio_option_rule)
        self.assertIn("overflow-wrap: break-word;", radio_option_rule.group(1))
        self.assertIn("word-break: normal;", radio_option_rule.group(1))
        self.assertNotIn("overflow-wrap: anywhere;", radio_option_rule.group(1))
        narrow_regular_rule = re.search(
            r"\.field \.radio-option:not\(\.radio-option-rich\)\s*\{([^}]*)\}",
            css,
            re.S,
        )
        self.assertIsNotNone(narrow_regular_rule)
        self.assertIn("padding: 0.45rem 0.5rem;", narrow_regular_rule.group(1))
        self.assertIn("font-size: 0.84rem;", narrow_regular_rule.group(1))
        narrow_regular_radio = re.search(
            r'\.field \.radio-option:not\(\.radio-option-rich\) input\[type="radio"\]\s*\{([^}]*)\}',
            css,
            re.S,
        )
        self.assertIsNotNone(narrow_regular_radio)
        self.assertIn("width: 1rem;", narrow_regular_radio.group(1))
        self.assertIn("height: 1rem;", narrow_regular_radio.group(1))
        weekday_rule = re.search(
            r"\.rhythm-fieldset \.weekday-chip\s*\{([^}]*)\}", css, re.S
        )
        self.assertIsNotNone(weekday_rule)
        self.assertIn("min-height: 44px;", weekday_rule.group(1))
        self.assertIn("min-width: 44px;", weekday_rule.group(1))
        self.assertIn("var(--control-border)", weekday_rule.group(1))
        self.assertIn("var(--control-bg)", weekday_rule.group(1))
        focused = re.search(
            r"\.rhythm-fieldset \.weekday-chip:has\(input:focus-visible\)\s*\{([^}]*)\}",
            css,
            re.S,
        )
        self.assertIsNotNone(focused)
        self.assertIn("3px solid var(--focus-ring);", focused.group(1))
        narrow = css.split("@container (max-width: 15rem)", 1)[1].split(
            "@media (any-pointer: coarse)", 1
        )[0]
        self.assertIn(".form-card { padding: 1rem clamp(0.5rem, 3vw, 1.4rem); }", narrow)
        self.assertIn("font-size: 0.86rem;", narrow)

    def test_rhythm_copy_absent_from_retired_strings(self):
        base = Path(__file__).resolve().parents[1] / "templates" / "households"
        for name in ("_task_card.html", "task_detail.html"):
            markup = (base / name).read_text(encoding="utf-8")
            with self.subTest(template=name):
                self.assertNotIn("No target set", markup)
                self.assertNotIn("Target every {{", markup)
                self.assertNotIn("Target every X", markup)
                self.assertNotIn("target interval, not deadlines", markup)
        calendar_markup = (base / "calendar.html").read_text(encoding="utf-8")
        self.assertIn(
            "Estimates from last completion and target rhythm, plus recorded next dates.",
            calendar_markup,
        )
        self.assertNotIn("target-interval suggestions", calendar_markup)
