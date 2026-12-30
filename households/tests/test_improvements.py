import hashlib
import json
import os
import re
import struct
from datetime import date, datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from django.contrib.auth.models import User
from django.db import IntegrityError
from django.db.models.query import QuerySet
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from homecycle.settings import resolve_time_zone
from households.forms import (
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
from households.views import add_task_summary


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

        page = self.client.get(reverse("signup"))
        self.assertContains(page, 'name="description"')
        self.assertContains(page, "apple-touch-icon")
        self.assertContains(page, "households/app.js")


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
        self.assertContains(edit, "Update how this task is named, targeted, or classified.")
        self.assertNotContains(edit, "+ Add task")
        create = self.client.get(reverse("task_create"))
        self.assertNotContains(create, "+ Add task")
        schedule = self.client.get(reverse("schedule"))
        html = schedule.content.decode()
        self.assertIn("data-confirm=", html)
        self.assertIn("button-danger", html)
        self.assertNotContains(schedule, "+ Add task")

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
        self.assertContains(detail, "+ Add task")

    def test_read_only_views_reject_post_and_signup_rejects_other_methods(self):
        self.task.archived_at = timezone.now()
        self.task.save(update_fields=("archived_at",))
        for name, kwargs in (
            ("household_members", {}),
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
        self.assertIn('window.matchMedia("(max-width: 42.5em)")', app_js)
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
        self.assertIn(".page-heading > div { min-width: 0; flex: 1 1 16rem; }", app_css)
        self.assertIn(".history-card-main { min-width: 0; flex: 1 1 14rem; }", app_css)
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
            'class="form-errors" role="alert" tabindex="-1" '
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
