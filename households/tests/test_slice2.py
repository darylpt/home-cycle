import hashlib
import json
import re
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

from django.contrib.auth.models import User
from django.template.defaultfilters import date as format_date
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from households.forms import CompletionForm, TaskForm
from households.models import (
    Completion,
    CompletionRevision,
    Household,
    Invitation,
    Membership,
    Task,
    TaskCategory,
    normalize_completion_note,
)
from households.views import add_task_summary, calendar_query, month_from_query


class Slice2BaseTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="slice2-member",
            password="Slice2-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.task = Task.objects.create(household=self.household, name="Care")
        self.today = timezone.localdate()
        self.client.force_login(self.user)


class MembershipMiddlewareTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.memberless = User.objects.create_user(
            username="memberless",
            password="Memberless-pass-42!",
        )

    def test_authenticated_user_without_membership_gets_friendly_403(self):
        self.client.force_login(self.memberless)
        for name in ("schedule", "household_members", "settings", "task_create", "archived_tasks"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 403)
                self.assertContains(
                    response,
                    "No household access",
                    status_code=403,
                )
                self.assertContains(
                    response,
                    "Ask a household member for a new invitation link",
                    status_code=403,
                )
                self.assertContains(
                    response,
                    reverse("logout"),
                    status_code=403,
                )

    def test_member_can_access_household_routes(self):
        response = self.client.get(reverse("schedule"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(reverse("household_members")).status_code, 200)
        self.assertEqual(self.client.get(reverse("settings")).status_code, 200)

    def test_memberless_user_can_sign_out_and_open_an_invitation(self):
        self.client.force_login(self.memberless)
        logout_response = self.client.post(reverse("logout"))
        self.assertRedirects(logout_response, reverse("login"))
        schedule_response = self.client.get(reverse("schedule"))
        self.assertRedirects(
            schedule_response,
            f"{reverse('login')}?next={quote(reverse('schedule'), safe='')}",
        )

        token = "memberless-token"
        Invitation.objects.create(
            household=self.household,
            created_by=self.user,
            token_digest=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(days=7),
        )
        self.client.force_login(self.memberless)
        invite_path = reverse("invitation_accept", kwargs={"token": token})
        invite_page = self.client.get(invite_path)
        self.assertEqual(invite_page.status_code, 200)
        self.assertContains(invite_page, "Join household")
        self.assertContains(invite_page, "Invited by slice2-member")
        join_response = self.client.post(invite_path)
        self.assertRedirects(join_response, reverse("schedule"))
        self.assertTrue(
            Membership.objects.filter(
                user=self.memberless,
                household=self.household,
            ).exists()
        )
        self.assertEqual(self.client.get(reverse("schedule")).status_code, 200)

    def test_offline_page_is_reachable_for_memberless_user(self):
        self.client.force_login(self.memberless)
        response = self.client.get(reverse("offline"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You are offline")
        sw_response = self.client.get("/service-worker.js")
        self.assertEqual(sw_response.status_code, 200)

    def test_memberless_user_gets_403_for_calendar_and_post_mutations(self):
        self.client.force_login(self.memberless)
        self.assertEqual(self.client.get(reverse("calendar")).status_code, 403)
        create_response = self.client.post(
            reverse("completion_create", args=[self.task.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.memberless.pk),
                "next": "/",
            },
        )
        self.assertEqual(create_response.status_code, 403)
        self.assertFalse(Completion.objects.filter(task=self.task).exists())
        archive_response = self.client.post(
            reverse("task_archive", args=[self.task.pk])
        )
        self.assertEqual(archive_response.status_code, 403)
        self.task.refresh_from_db()
        self.assertIsNone(self.task.archived_at)

    def test_memberless_invitation_pages_hide_household_navigation(self):
        token = "memberless-nav-token"
        Invitation.objects.create(
            household=self.household,
            created_by=self.user,
            token_digest=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(days=7),
        )
        self.client.force_login(self.memberless)
        invite_page = self.client.get(
            reverse("invitation_accept", kwargs={"token": token})
        )
        self.assertEqual(invite_page.status_code, 200)
        self.assertNotContains(invite_page, 'class="primary-nav"')
        self.assertNotContains(invite_page, 'class="mobile-nav"')
        self.assertNotContains(invite_page, "+ Add task")
        self.assertContains(invite_page, "Sign out")

        unavailable = self.client.get(
            reverse("invitation_accept", kwargs={"token": "bad-token"})
        )
        self.assertEqual(unavailable.status_code, 410)
        self.assertNotContains(
            unavailable,
            "Back to care tasks",
            status_code=410,
        )
        self.assertContains(unavailable, reverse("logout"), status_code=410)


class InvitationReasonTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.existing_member = User.objects.create_user(
            username="existing-member",
            password="Existing-pass-42!",
        )
        Membership.objects.create(
            user=self.existing_member,
            household=Household.objects.create(),
        )
        self.token = "reason-token"
        self.invitation = Invitation.objects.create(
            household=self.household,
            created_by=self.user,
            token_digest=hashlib.sha256(self.token.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(days=7),
        )
        self.path = reverse("invitation_accept", kwargs={"token": self.token})

    def test_already_member_gets_distinct_copy(self):
        self.client.force_login(self.existing_member)
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 410)
        self.assertContains(response, "Invitation unavailable", status_code=410)
        self.assertContains(
            response,
            "already belong to a household",
            status_code=410,
        )
        self.assertContains(response, "Back to care tasks", status_code=410)
        self.assertContains(response, reverse("logout"), status_code=410)
        self.assertNotContains(
            response,
            "expired, was revoked, or has already been used",
            status_code=410,
        )

    def test_generic_unavailable_keeps_original_copy(self):
        response = self.client.get(
            reverse("invitation_accept", kwargs={"token": "missing-token"})
        )
        self.assertEqual(response.status_code, 410)
        self.assertContains(response, "Invitation unavailable", status_code=410)
        self.assertContains(
            response,
            "expired, was revoked, or has already been used",
            status_code=410,
        )
        self.assertNotContains(response, "already belong to a household", status_code=410)

    def test_accept_page_shows_inviter_when_available(self):
        self.client.logout()
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Invited by slice2-member")


class CompletionAuditAndNoOpTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
        )

    def test_task_detail_shows_edited_badge_and_revision_history(self):
        older = self.today - timedelta(days=2)
        response = self.client.post(
            reverse(
                "completion_edit",
                args=[self.task.pk, self.completion.pk],
            ),
            {"completed_on": older.isoformat(), "attributed_to": ""},
        )
        self.assertRedirects(
            response,
            reverse("task_detail", args=[self.task.pk]),
        )
        revision = CompletionRevision.objects.get(completion=self.completion)
        self.assertEqual(revision.changed_by, self.user)

        detail = self.client.get(reverse("task_detail", args=[self.task.pk]))
        self.assertContains(detail, "Edited")
        self.assertContains(detail, "Correction history (1)")
        self.assertContains(detail, "Changed by slice2-member")
        self.assertContains(detail, "No member attributed")
        self.assertContains(detail, self.today.strftime("%b %-d, %Y"))
        self.assertContains(detail, older.strftime("%b %-d, %Y"))

        undo_response = self.client.post(
            reverse(
                "completion_undo",
                args=[self.task.pk, self.completion.pk, revision.pk],
            ),
            follow=True,
        )
        self.assertContains(undo_response, "Correction undone.")
        self.assertContains(undo_response, "Undone")
        self.assertContains(undo_response, "Edited")

    def test_noop_correction_shows_info_message_without_revision(self):
        response = self.client.post(
            reverse(
                "completion_edit",
                args=[self.task.pk, self.completion.pk],
            ),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="message message-info"')
        self.assertContains(response, "No changes to save.")
        self.assertFalse(CompletionRevision.objects.exists())


class CompletionNoteFormAndHistoryTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.create_url = reverse("completion_create", args=[self.task.pk])

    def test_completion_create_and_edit_forms_render_accessible_optional_textarea(self):
        create_response = self.client.get(self.create_url)
        self.assertEqual(create_response.status_code, 200)
        html = create_response.content.decode()
        self.assertIn('<label for="id_note">Note (optional)</label>', html)
        self.assertIn('id="id_note_helptext"', html)
        self.assertIn(
            "Optional context to remember, such as vet instructions or what happened.",
            html,
        )
        self.assertIn('aria-describedby="id_note_helptext"', html)
        self.assertRegex(html, r'<textarea[^>]*name="note"[^>]*rows="3"')
        self.assertRegex(html, r'<textarea[^>]*maxlength="2000"')
        note_row = html.split('<label for="id_note">', 1)[1].split("</div>", 1)[0]
        self.assertNotIn("required-mark", note_row)
        date_row = html.split('<label for="id_completed_on">', 1)[1].split("</div>", 1)[0]
        self.assertIn("required-mark", date_row)
        self.assertIn("Required", date_row)
        self.assertNotIn("style=", html)

        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            note="Saved note",
        )
        edit_response = self.client.get(
            reverse("completion_edit", args=[self.task.pk, completion.pk])
        )
        self.assertEqual(edit_response.status_code, 200)
        edit_html = edit_response.content.decode()
        self.assertIn('<label for="id_note">Note (optional)</label>', edit_html)
        self.assertRegex(edit_html, r"<textarea[^>]*>\s*Saved note</textarea>")
        self.assertIn(
            "Adjust the date, attribution, or note for this completion.",
            edit_html,
        )

    def test_create_stores_normalized_note_and_preserves_safe_next(self):
        older = self.today - timedelta(days=1)
        next_url = "/calendar/?month=2026-01"
        response = self.client.post(
            self.create_url,
            {
                "completed_on": older.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "  Vet said:\n  rest 2 days\n\nBring meds  ",
                "next": next_url,
            },
        )
        self.assertRedirects(response, next_url)
        completion = Completion.objects.get(task=self.task, completed_on=older)
        self.assertEqual(
            completion.note,
            "Vet said:\n  rest 2 days\n\nBring meds",
        )
        self.assertEqual(completion.attributed_to, self.user)

        older_two = self.today - timedelta(days=2)
        blank_response = self.client.post(
            self.create_url,
            {
                "completed_on": older_two.isoformat(),
                "attributed_to": "",
                "note": " \t\n ",
            },
        )
        self.assertRedirects(
            blank_response,
            reverse("task_detail", args=[self.task.pk]),
        )
        blank_completion = Completion.objects.get(
            task=self.task,
            completed_on=older_two,
        )
        self.assertEqual(blank_completion.note, "")

    def test_note_validation_max_length_and_existing_rules_unchanged(self):
        older = self.today - timedelta(days=1)
        too_long = self.client.post(
            self.create_url,
            {
                "completed_on": older.isoformat(),
                "attributed_to": "",
                "note": "x" * 2001,
            },
        )
        self.assertEqual(too_long.status_code, 200)
        self.assertIn("note", too_long.context["form"].errors)
        self.assertIn(
            "at most 2000 characters",
            too_long.context["form"].errors["note"][0],
        )
        html = too_long.content.decode()
        self.assertIn('id="id_note_error"', html)
        self.assertIn(
            'aria-describedby="id_note_helptext id_note_error"',
            html,
        )
        self.assertRegex(html, r'<textarea[^>]*aria-invalid="true"')
        self.assertLess(
            html.index('id="id_note_error"'),
            html.index('id="id_note_helptext"'),
        )
        self.assertFalse(Completion.objects.exists())

        duplicate = self.client.post(
            self.create_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": "",
                "note": "Duplicate date note",
            },
        )
        self.assertRedirects(
            duplicate,
            reverse("task_detail", args=[self.task.pk]),
        )
        duplicate_response = self.client.post(
            self.create_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": "",
                "note": "Another duplicate date note",
            },
        )
        self.assertEqual(duplicate_response.status_code, 200)
        self.assertEqual(
            duplicate_response.context["form"].errors["completed_on"],
            ["A completion already exists on this date."],
        )
        self.assertEqual(self.task.completions.count(), 1)
        self.assertEqual(self.task.completions.get().note, "Duplicate date note")

        future_response = self.client.post(
            self.create_url,
            {
                "completed_on": (self.today + timedelta(days=1)).isoformat(),
                "attributed_to": "",
                "note": "Future note",
            },
        )
        self.assertEqual(future_response.status_code, 200)
        self.assertEqual(
            future_response.context["form"].errors["completed_on"],
            ["Completion date cannot be in the future."],
        )
        self.assertEqual(self.task.completions.count(), 1)

        other_user = User.objects.create_user(username="other-note-member")
        other_household = Household.objects.create()
        Membership.objects.create(user=other_user, household=other_household)
        attribution_response = self.client.post(
            self.create_url,
            {
                "completed_on": (self.today - timedelta(days=3)).isoformat(),
                "attributed_to": str(other_user.pk),
                "note": "Another household attribution",
            },
        )
        self.assertEqual(attribution_response.status_code, 200)
        self.assertIn("attributed_to", attribution_response.context["form"].errors)
        self.assertEqual(self.task.completions.count(), 1)

    def test_noop_edit_with_normalized_same_note_creates_no_revision(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Keep note",
        )
        response = self.client.post(
            reverse("completion_edit", args=[self.task.pk, completion.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "  Keep note \n",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="message message-info"')
        self.assertContains(response, "No changes to save.")
        self.assertFalse(CompletionRevision.objects.exists())
        completion.refresh_from_db()
        self.assertEqual(completion.note, "Keep note")

    def test_note_only_edit_creates_revision_and_history(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Old note",
        )
        edit_url = reverse("completion_edit", args=[self.task.pk, completion.pk])
        response = self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "New note",
            },
            follow=True,
        )
        self.assertContains(response, "Completion corrected.")
        completion.refresh_from_db()
        self.assertEqual(completion.note, "New note")
        self.assertEqual(completion.completed_on, self.today)
        self.assertEqual(completion.attributed_to, self.user)
        revision = CompletionRevision.objects.get(completion=completion)
        self.assertEqual(revision.previous_note, "Old note")
        self.assertEqual(revision.new_note, "New note")
        self.assertEqual(revision.previous_completed_on, self.today)
        self.assertEqual(revision.new_completed_on, self.today)
        self.assertTrue(revision.note_changed)
        self.assertFalse(revision.has_long_note_change)

        detail = self.client.get(reverse("task_detail", args=[self.task.pk]))
        html = detail.content.decode()
        self.assertIn("Edited", html)
        self.assertIn("Correction history (1)", html)
        self.assertIn('class="revision-note-change"', html)
        self.assertIn('<span class="revision-note-label">Note:</span>', html)
        self.assertIn('<span class="revision-note-preview">Old note</span>', html)
        self.assertIn('<span class="revision-note-preview">New note</span>', html)
        self.assertIn('<span class="visually-hidden"> changed to </span>', html)
        self.assertNotIn("Show full note change", html)
        self.assertIn('<p class="history-note-text">New note</p>', html)
        self.assertNotIn("Old note", html.split('class="history-note"', 1)[1].split("</div>", 1)[0])
        self.assertNotIn("style=", html)

    def test_date_or_attribution_only_revision_has_no_note_change_line(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Same note",
        )
        older = self.today - timedelta(days=2)
        self.client.post(
            reverse("completion_edit", args=[self.task.pk, completion.pk]),
            {
                "completed_on": older.isoformat(),
                "attributed_to": "",
                "note": "Same note",
            },
        )
        revision = CompletionRevision.objects.get(completion=completion)
        self.assertEqual(revision.previous_note, "Same note")
        self.assertEqual(revision.new_note, "Same note")
        self.assertFalse(revision.note_changed)
        detail = self.client.get(reverse("task_detail", args=[self.task.pk]))
        self.assertNotIn('class="revision-note-change"', detail.content.decode())
        self.assertNotContains(detail, "Show full note change")
        self.assertContains(detail, "Same note")

    def test_undo_restores_note_and_legacy_revision_restores_blank_note(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Original note",
        )
        self.client.post(
            reverse("completion_edit", args=[self.task.pk, completion.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "Updated note",
            },
        )
        revision = CompletionRevision.objects.get(completion=completion)
        undo_response = self.client.post(
            reverse(
                "completion_undo",
                args=[self.task.pk, completion.pk, revision.pk],
            ),
            follow=True,
        )
        self.assertContains(undo_response, "Correction undone.")
        self.assertContains(undo_response, "Undone")
        self.assertContains(undo_response, "Edited")
        self.assertContains(undo_response, "Original note")
        completion.refresh_from_db()
        revision.refresh_from_db()
        self.assertEqual(completion.note, "Original note")
        self.assertEqual(completion.completed_on, self.today)
        self.assertEqual(completion.attributed_to, self.user)
        self.assertIsNotNone(revision.undone_at)

        legacy_task = Task.objects.create(household=self.household, name="Legacy note task")
        legacy_completion = Completion.objects.create(
            task=legacy_task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Current note",
        )
        legacy_revision = CompletionRevision.objects.create(
            completion=legacy_completion,
            previous_completed_on=self.today - timedelta(days=1),
            previous_attributed_to=None,
            new_completed_on=self.today,
            new_attributed_to=self.user,
            changed_by=self.user,
        )
        legacy_detail = self.client.get(
            reverse("task_detail", args=[legacy_task.pk])
        )
        legacy_html = legacy_detail.content.decode()
        self.assertIn("Correction history (1)", legacy_html)
        self.assertNotIn('class="revision-note-change"', legacy_html)
        self.assertIn("Current note", legacy_html)
        legacy_undo = self.client.post(
            reverse(
                "completion_undo",
                args=[legacy_task.pk, legacy_completion.pk, legacy_revision.pk],
            ),
            follow=True,
        )
        self.assertContains(legacy_undo, "Correction undone.")
        legacy_completion.refresh_from_db()
        self.assertEqual(legacy_completion.note, "")
        self.assertEqual(
            legacy_completion.completed_on,
            self.today - timedelta(days=1),
        )
        self.assertIsNone(legacy_completion.attributed_to_id)
        detail_after = self.client.get(reverse("task_detail", args=[legacy_task.pk]))
        self.assertNotIn('class="history-note-text"', detail_after.content.decode())

    def test_detail_escapes_multiline_note_and_omits_blank_notes(self):
        note = 'Vet visit\n<script>alert("x")</script>\n<b>not bold</b> & text'
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
            note=note,
        )
        Completion.objects.create(
            task=self.task,
            completed_on=self.today - timedelta(days=1),
        )
        response = self.client.get(reverse("task_detail", args=[self.task.pk]))
        html = response.content.decode()
        self.assertIn('class="history-note-text"', html)
        self.assertEqual(html.count('class="history-note"'), 1)
        self.assertIn(
            "Vet visit\n&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;\n"
            "&lt;b&gt;not bold&lt;/b&gt; &amp; text",
            html,
        )
        self.assertNotIn('<script>alert("x")</script>', html)
        self.assertNotIn("<b>not bold</b>", html)
        self.assertEqual(html.count("history-note-text"), 1)
        self.assertIn("Vet visit", html)
        self.assertIn(completion.completed_on.strftime("%b %-d, %Y"), html)

    def test_long_note_revision_shows_concise_preview_and_full_change(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Initial short",
        )
        long_new = "Long detail line one\n" + "word " * 30 + "END"
        self.client.post(
            reverse("completion_edit", args=[self.task.pk, completion.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": long_new,
            },
        )
        revision = CompletionRevision.objects.get(completion=completion)
        self.assertTrue(revision.note_changed)
        self.assertTrue(revision.has_long_note_change)
        html = self.client.get(
            reverse("task_detail", args=[self.task.pk])
        ).content.decode()
        self.assertIn('<details class="revision-note-full">', html)
        self.assertIn("<span>Show full note change</span>", html)
        self.assertIn('class="icon icon-chevron-down"', html)
        self.assertIn("Previous note", html)
        self.assertIn("New note", html)
        self.assertIn('class="revision-note-full-text"', html)
        self.assertIn(long_new, html)
        change_snippet = html.split('class="revision-note-change"', 1)[1].split(
            "</p>", 1
        )[0]
        self.assertIn("Initial short", change_snippet)
        self.assertIn("…", change_snippet)
        self.assertNotIn("END", change_snippet)

    def test_newline_short_note_change_still_offers_full_change(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            note="Short",
        )
        self.client.post(
            reverse("completion_edit", args=[self.task.pk, completion.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": "",
                "note": "Line one\nLine two",
            },
        )
        revision = CompletionRevision.objects.get(completion=completion)
        self.assertTrue(revision.note_changed)
        self.assertTrue(revision.has_long_note_change)
        response = self.client.get(reverse("task_detail", args=[self.task.pk]))
        self.assertContains(response, "Show full note change")

    def test_notes_do_not_change_task_summary_or_enter_schedule(self):
        dates = [self.today - timedelta(days=12), self.today - timedelta(days=7), self.today]
        plain_task = Task.objects.create(
            household=self.household,
            name="Plain cadence",
            target_interval_days=4,
        )
        noted_task = Task.objects.create(
            household=self.household,
            name="Noted cadence",
            target_interval_days=4,
        )
        for day in dates:
            Completion.objects.create(task=plain_task, completed_on=day)
            Completion.objects.create(
                task=noted_task,
                completed_on=day,
                attributed_to=self.user,
                note="Distinctive schedule-hidden note\nsecond line",
            )
        add_task_summary(plain_task, dates)
        add_task_summary(noted_task, dates)
        for attr in (
            "completion_date_count",
            "last_completed_on",
            "days_since_last_completed",
            "observed_median_days",
            "suggested_date",
        ):
            self.assertEqual(getattr(noted_task, attr), getattr(plain_task, attr))
        schedule = self.client.get(reverse("schedule"))
        self.assertNotContains(schedule, "Distinctive schedule-hidden note")
        detail = self.client.get(reverse("task_detail", args=[noted_task.pk]))
        self.assertContains(detail, "Distinctive schedule-hidden note")

    def test_calendar_completed_note_indicator_legend_and_body_absence(self):
        month_start = (self.today.replace(day=1) - timedelta(days=1)).replace(day=1)
        self.task.target_interval_days = 5
        self.task.save(update_fields=("target_interval_days",))
        Completion.objects.create(
            task=self.task,
            completed_on=month_start,
            note="Unique calendar secret note body",
        )
        response = self.client.get(
            reverse("calendar"),
            {"month": month_start.strftime("%Y-%m")},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["has_note_entries"])
        entries = [
            entry for day in response.context["days"] for entry in day["entries"]
        ]
        completed = next(entry for entry in entries if entry["kind"] == "completed")
        self.assertTrue(completed["has_note"])
        suggested = next(entry for entry in entries if entry["kind"] == "suggested")
        self.assertFalse(suggested.get("has_note", False))
        html = response.content.decode()
        self.assertEqual(html.count('class="calendar-entry-note"'), 2)
        self.assertRegex(
            html,
            r'<span class="calendar-entry-note"><svg class="icon icon-note"[^>]*aria-hidden="true"',
        )
        self.assertEqual(html.count('<span class="visually-hidden">Has note</span>'), 2)
        self.assertIn("calendar-legend-chip is-note", html)
        self.assertIn("<span>Has note</span>", html)
        self.assertNotIn("Unique calendar secret note body", html)
        self.assertNotIn("style=", html)

    def test_calendar_without_notes_has_no_indicator_or_legend_item(self):
        month_start = (self.today.replace(day=1) - timedelta(days=1)).replace(day=1)
        self.task.target_interval_days = 5
        self.task.save(update_fields=("target_interval_days",))
        Completion.objects.create(task=self.task, completed_on=month_start)
        response = self.client.get(
            reverse("calendar"),
            {"month": month_start.strftime("%Y-%m")},
        )
        self.assertFalse(response.context["has_note_entries"])
        entries = [
            entry for day in response.context["days"] for entry in day["entries"]
        ]
        self.assertTrue(all(not entry.get("has_note") for entry in entries))
        html = response.content.decode()
        self.assertNotIn("calendar-entry-note", html)
        self.assertNotIn("calendar-legend-chip is-note", html)
        self.assertNotIn("Has note", html)
        self.assertIn("calendar-legend-chip is-completed", html)
        self.assertIn("calendar-legend-chip is-suggested", html)

    def test_archived_completion_with_note_keeps_archived_marker_and_indicator(self):
        month_start = (self.today.replace(day=1) - timedelta(days=1)).replace(day=1)
        archived = Task.objects.create(
            household=self.household,
            name="Archived noted task",
            archived_at=timezone.now(),
        )
        Completion.objects.create(
            task=archived,
            completed_on=month_start,
            note="Archived note body",
        )
        response = self.client.get(
            reverse("calendar"),
            {"month": month_start.strftime("%Y-%m")},
        )
        self.assertTrue(response.context["has_archived_entries"])
        self.assertTrue(response.context["has_note_entries"])
        html = response.content.decode()
        self.assertIn("calendar-entry is-completed is-archived", html)
        self.assertRegex(
            html,
            r'(?s)<li class="calendar-entry is-completed is-archived">.*?'
            r'<span class="calendar-entry-note">.*?</span>.*?'
            r'<span class="calendar-entry-archived">.*?Archived.*?</span>.*?</a>',
        )
        self.assertIn("calendar-legend-chip is-archived", html)
        self.assertIn("calendar-legend-chip is-note", html)
        self.assertNotIn("Archived note body", html)

    def test_calendar_filters_show_note_indicator_only_for_matching_completions(self):
        month_start = (self.today.replace(day=1) - timedelta(days=1)).replace(day=1)
        root = TaskCategory.resolve(self.household, "Dogs", None)
        subcategory = TaskCategory.resolve(self.household, "Dogs", "Bath")
        other_root = TaskCategory.resolve(self.household, "Cats", None)
        other_subcategory = TaskCategory.resolve(self.household, "Cats", "Litter")
        noted_task = Task.objects.create(
            household=self.household,
            name="Noted filter task",
            category=subcategory,
        )
        other_task = Task.objects.create(
            household=self.household,
            name="Other filter task",
            category=other_subcategory,
        )
        Completion.objects.create(
            task=noted_task,
            completed_on=month_start,
            note="Filtered secret note",
        )
        Completion.objects.create(task=other_task, completed_on=month_start)
        month = month_start.strftime("%Y-%m")

        for filters in (
            {"task": noted_task.pk},
            {"category": root.pk},
            {"category": root.pk, "subcategory": subcategory.pk},
        ):
            with self.subTest(filters=filters):
                response = self.client.get(
                    reverse("calendar"),
                    {"month": month, **filters},
                )
                self.assertTrue(response.context["has_note_entries"])
                entries = [
                    entry
                    for day in response.context["days"]
                    for entry in day["entries"]
                ]
                self.assertEqual(
                    [entry["task"].pk for entry in entries],
                    [noted_task.pk],
                )
                self.assertTrue(entries[0]["has_note"])
                html = response.content.decode()
                self.assertEqual(html.count('class="calendar-entry-note"'), 2)
                self.assertIn("calendar-legend-chip is-note", html)
                self.assertEqual(html.count('aria-current="true"'), 1)
                self.assertNotIn("Filtered secret note", html)

        for filters in (
            {"task": other_task.pk},
            {"category": other_root.pk},
            {"category": other_root.pk, "subcategory": other_subcategory.pk},
        ):
            with self.subTest(filters=filters):
                response = self.client.get(
                    reverse("calendar"),
                    {"month": month, **filters},
                )
                self.assertFalse(response.context["has_note_entries"])
                html = response.content.decode()
                self.assertNotIn("calendar-entry-note", html)
                self.assertNotIn("calendar-legend-chip is-note", html)
                self.assertEqual(html.count('aria-current="true"'), 1)

    def test_crlf_multiline_create_at_normalized_limit_and_over_limit_rejected(self):
        normalized = "\n".join(["x" * 19] * 100) + "y"
        self.assertEqual(len(normalized), 2000)
        raw_crlf = normalized.replace("\n", "\r\n")
        self.assertGreater(len(raw_crlf), 2000)

        older = self.today - timedelta(days=1)
        response = self.client.post(
            self.create_url,
            {
                "completed_on": older.isoformat(),
                "attributed_to": "",
                "note": raw_crlf,
            },
        )
        self.assertRedirects(
            response,
            reverse("task_detail", args=[self.task.pk]),
        )
        completion = Completion.objects.get(task=self.task, completed_on=older)
        self.assertEqual(completion.note, normalized)
        self.assertNotIn("\r", completion.note)
        self.assertEqual(len(completion.note), 2000)

        too_long_normalized = normalized + "z"
        self.assertEqual(len(too_long_normalized), 2001)
        older_two = self.today - timedelta(days=2)
        rejected = self.client.post(
            self.create_url,
            {
                "completed_on": older_two.isoformat(),
                "attributed_to": "",
                "note": too_long_normalized.replace("\n", "\r\n"),
            },
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertIn("at most 2000 characters", rejected.context["form"].errors["note"][0])
        self.assertFalse(
            Completion.objects.filter(
                task=self.task, completed_on=older_two
            ).exists()
        )

    def test_crlf_noop_edit_against_lf_note_and_legacy_crlf_row_creates_no_revision(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Line one\nLine two",
        )
        edit_url = reverse("completion_edit", args=[self.task.pk, completion.pk])
        noop = self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "  Line one\r\nLine two  ",
            },
            follow=True,
        )
        self.assertContains(noop, 'class="message message-info"')
        self.assertContains(noop, "No changes to save.")
        self.assertFalse(CompletionRevision.objects.exists())
        completion.refresh_from_db()
        self.assertEqual(completion.note, "Line one\nLine two")

        Completion.objects.filter(pk=completion.pk).update(
            note="Line one\r\nLine two"
        )
        legacy_noop = self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "Line one\nLine two",
            },
            follow=True,
        )
        self.assertContains(legacy_noop, "No changes to save.")
        self.assertFalse(CompletionRevision.objects.exists())

        older = self.today - timedelta(days=1)
        self.client.post(
            edit_url,
            {
                "completed_on": older.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "Line one\r\nLine two",
            },
        )
        revision = CompletionRevision.objects.get(completion=completion)
        self.assertEqual(revision.previous_note, "Line one\nLine two")
        self.assertEqual(revision.new_note, "Line one\nLine two")
        self.assertFalse(revision.note_changed)
        completion.refresh_from_db()
        self.assertEqual(completion.note, "Line one\nLine two")
        self.assertEqual(completion.completed_on, older)

    def test_note_add_and_clear_edits_render_all_no_note_template_branches(self):
        long_note = "Long line one\n" + "word " * 40 + "END"
        scenarios = (
            ("blank-short", "", "Added", False),
            ("short-blank", "Old", "  \n ", False),
            ("blank-long", "", long_note, True),
            ("long-blank", long_note, " \r\n ", True),
        )
        for name, initial_note, posted_note, expect_full in scenarios:
            with self.subTest(scenario=name):
                task = Task.objects.create(
                    household=self.household,
                    name=f"Note branch {name}",
                )
                completion = Completion.objects.create(
                    task=task,
                    completed_on=self.today,
                    attributed_to=self.user,
                    note=initial_note,
                )
                response = self.client.post(
                    reverse("completion_edit", args=[task.pk, completion.pk]),
                    {
                        "completed_on": self.today.isoformat(),
                        "attributed_to": str(self.user.pk),
                        "note": posted_note,
                    },
                )
                self.assertRedirects(
                    response,
                    reverse("task_detail", args=[task.pk]),
                )
                expected_previous = normalize_completion_note(initial_note)
                expected_new = normalize_completion_note(posted_note)
                revision = CompletionRevision.objects.get(completion=completion)
                self.assertEqual(revision.previous_note, expected_previous)
                self.assertEqual(revision.new_note, expected_new)
                self.assertTrue(revision.note_changed)
                self.assertEqual(revision.has_long_note_change, expect_full)
                completion.refresh_from_db()
                self.assertEqual(completion.note, expected_new)

                detail = self.client.get(
                    reverse("task_detail", args=[task.pk])
                ).content.decode()
                change_snippet = detail.split(
                    'class="revision-note-change"', 1
                )[1].split("</p>", 1)[0]
                if expected_previous:
                    self.assertIn("revision-note-preview", change_snippet)
                else:
                    self.assertIn(
                        '<span class="revision-note-empty">No note</span>',
                        change_snippet,
                    )
                if expected_new:
                    self.assertIn("revision-note-preview", change_snippet)
                else:
                    self.assertIn(
                        '<span class="revision-note-empty">No note</span>',
                        change_snippet,
                    )
                if expect_full:
                    self.assertIn('<details class="revision-note-full">', detail)
                    full_snippet = detail.split(
                        '<details class="revision-note-full">', 1
                    )[1]
                    self.assertEqual(
                        full_snippet.count(
                            '<p class="revision-note-full-empty">No note</p>'
                        ),
                        1,
                    )
                    self.assertEqual(
                        full_snippet.count('class="revision-note-full-text"'),
                        1,
                    )
                    self.assertIn(long_note, full_snippet)
                else:
                    self.assertNotIn('class="revision-note-full"', detail)

    def test_revision_note_preview_and_full_text_escape_html(self):
        task = Task.objects.create(household=self.household, name="Escaped revisions")
        completion = Completion.objects.create(
            task=task,
            completed_on=self.today,
            attributed_to=self.user,
            note="<i>old tag</i>",
        )
        new_note = (
            "<b>new tag</b>\n"
            + "long text " * 20
            + "<script>alert(1)</script>"
        )
        self.client.post(
            reverse("completion_edit", args=[task.pk, completion.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": new_note,
            },
        )
        detail = self.client.get(reverse("task_detail", args=[task.pk])).content.decode()
        change_snippet = detail.split(
            'class="revision-note-change"', 1
        )[1].split("</p>", 1)[0]
        full_snippet = detail.split(
            '<details class="revision-note-full">', 1
        )[1]
        for escaped in (
            "&lt;i&gt;old tag&lt;/i&gt;",
            "&lt;b&gt;new tag&lt;/b&gt;",
            "&lt;script&gt;alert(1)&lt;/script&gt;",
        ):
            self.assertIn(escaped, full_snippet)
        self.assertIn("&lt;i&gt;old tag&lt;/i&gt;", change_snippet)
        self.assertIn("&lt;b&gt;new tag&lt;/b&gt;", change_snippet)
        for snippet in (change_snippet, full_snippet):
            self.assertNotIn("<i>old tag</i>", snippet)
            self.assertNotIn("<b>new tag</b>", snippet)
            self.assertNotIn("<script>alert(1)</script>", snippet)

    def test_multi_step_note_undo_and_clearing_note_undo_restore(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Note A",
        )
        edit_url = reverse("completion_edit", args=[self.task.pk, completion.pk])
        self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "Note B",
            },
        )
        revision_b = CompletionRevision.objects.get(
            completion=completion, new_note="Note B"
        )
        self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": "Note C",
            },
        )
        revision_c = CompletionRevision.objects.get(
            completion=completion, new_note="Note C"
        )
        self.client.post(
            reverse(
                "completion_undo",
                args=[self.task.pk, completion.pk, revision_c.pk],
            )
        )
        completion.refresh_from_db()
        revision_c.refresh_from_db()
        revision_b.refresh_from_db()
        self.assertEqual(completion.note, "Note B")
        self.assertIsNotNone(revision_c.undone_at)
        self.assertIsNone(revision_b.undone_at)

        self.client.post(
            reverse(
                "completion_undo",
                args=[self.task.pk, completion.pk, revision_b.pk],
            )
        )
        completion.refresh_from_db()
        revision_b.refresh_from_db()
        self.assertEqual(completion.note, "Note A")
        self.assertIsNotNone(revision_b.undone_at)

        clear_task = Task.objects.create(
            household=self.household,
            name="Clearing note task",
        )
        clear_completion = Completion.objects.create(
            task=clear_task,
            completed_on=self.today,
            attributed_to=self.user,
            note="Keep this note",
        )
        self.client.post(
            reverse("completion_edit", args=[clear_task.pk, clear_completion.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "note": " \r\n\t ",
            },
        )
        clear_completion.refresh_from_db()
        self.assertEqual(clear_completion.note, "")
        clear_revision = CompletionRevision.objects.get(completion=clear_completion)
        self.assertEqual(clear_revision.previous_note, "Keep this note")
        self.assertEqual(clear_revision.new_note, "")
        cleared_detail = self.client.get(
            reverse("task_detail", args=[clear_task.pk])
        ).content.decode()
        self.assertNotIn('class="history-note"', cleared_detail)
        self.assertIn(
            '<span class="revision-note-empty">No note</span>',
            cleared_detail,
        )
        self.client.post(
            reverse(
                "completion_undo",
                args=[clear_task.pk, clear_completion.pk, clear_revision.pk],
            )
        )
        clear_completion.refresh_from_db()
        clear_revision.refresh_from_db()
        self.assertEqual(clear_completion.note, "Keep this note")
        self.assertIsNotNone(clear_revision.undone_at)
        restored_detail = self.client.get(
            reverse("task_detail", args=[clear_task.pk])
        )
        self.assertContains(restored_detail, "Keep this note")


class SafeNextTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.completion = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
        )

    def test_task_detail_rejects_external_next_and_handles_calendar_next(self):
        detail_url = reverse("task_detail", args=[self.task.pk])
        for bad_next in (
            "https://evil.example/steal",
            "//evil.example/steal",
            "http://evil.example/",
        ):
            with self.subTest(next=bad_next):
                response = self.client.get(detail_url, {"next": bad_next})
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "evil.example")
                self.assertContains(response, "Back to care tasks")
                self.assertContains(response, f'href="{reverse("schedule")}"')

        calendar_next = "/calendar/?month=2026-01"
        response = self.client.get(detail_url, {"next": calendar_next})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Back to calendar")
        self.assertContains(response, f'href="{calendar_next}"')

    def test_archived_task_detail_defaults_to_archived_back_label(self):
        self.task.archived_at = timezone.now()
        self.task.save(update_fields=("archived_at",))
        response = self.client.get(reverse("task_detail", args=[self.task.pk]))
        self.assertContains(response, "Back to archived tasks")
        self.assertContains(response, f'href="{reverse("archived_tasks")}"')

    def test_completion_create_uses_safe_next_and_rejects_external(self):
        older = self.today - timedelta(days=1)
        create_url = reverse("completion_create", args=[self.task.pk])
        bad_response = self.client.post(
            create_url,
            {
                "completed_on": older.isoformat(),
                "attributed_to": "",
                "next": "https://evil.example/steal",
            },
        )
        self.assertRedirects(
            bad_response,
            reverse("task_detail", args=[self.task.pk]),
        )

        older_two = self.today - timedelta(days=2)
        good_response = self.client.post(
            create_url,
            {
                "completed_on": older_two.isoformat(),
                "attributed_to": "",
                "next": "/calendar/?month=2026-01",
            },
        )
        self.assertRedirects(good_response, "/calendar/?month=2026-01")

        get_response = self.client.get(
            create_url,
            {"next": "https://evil.example/steal"},
        )
        self.assertNotContains(get_response, "evil.example")

    def test_completion_edit_and_undo_use_safe_next(self):
        edit_url = reverse(
            "completion_edit",
            args=[self.task.pk, self.completion.pk],
        )
        first_date = self.today - timedelta(days=3)
        edit_bad = self.client.post(
            edit_url,
            {
                "completed_on": first_date.isoformat(),
                "attributed_to": "",
                "next": "https://evil.example/steal",
            },
        )
        self.assertRedirects(
            edit_bad,
            reverse("task_detail", args=[self.task.pk]),
        )
        revision = CompletionRevision.objects.get(completion=self.completion)
        undo_url = reverse(
            "completion_undo",
            args=[self.task.pk, self.completion.pk, revision.pk],
        )
        undo_bad = self.client.post(undo_url, {"next": "https://evil.example/steal"})
        self.assertRedirects(
            undo_bad,
            reverse("task_detail", args=[self.task.pk]),
        )

        second_date = self.today - timedelta(days=4)
        edit_good = self.client.post(
            edit_url,
            {
                "completed_on": second_date.isoformat(),
                "attributed_to": "",
                "next": "/calendar/?month=2026-01",
            },
        )
        self.assertRedirects(edit_good, "/calendar/?month=2026-01")
        revision = CompletionRevision.objects.filter(
            completion=self.completion,
            undone_at__isnull=True,
        ).get()
        undo_good = self.client.post(
            reverse(
                "completion_undo",
                args=[self.task.pk, self.completion.pk, revision.pk],
            ),
            {"next": "/calendar/?month=2026-01"},
        )
        self.assertRedirects(undo_good, "/calendar/?month=2026-01")

    def test_malicious_next_rejected_for_detail_create_edit_and_undo(self):
        malicious_values = [
            "foo",
            "logout",
            "schedule",
            "   /calendar/",
            "///evil.example",
            "/\\evil.example",
            "javascript:alert(1)",
        ]
        detail_url = reverse("task_detail", args=[self.task.pk])
        for bad_next in malicious_values:
            with self.subTest(url="detail", next=bad_next):
                response = self.client.get(detail_url, {"next": bad_next})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["next"], "")
                self.assertContains(response, "Back to care tasks")

        create_url = reverse("completion_create", args=[self.task.pk])
        for index, bad_next in enumerate(malicious_values):
            day = self.today - timedelta(days=10 + index)
            with self.subTest(url="create", next=bad_next):
                response = self.client.post(
                    create_url,
                    {
                        "completed_on": day.isoformat(),
                        "attributed_to": "",
                        "next": bad_next,
                    },
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(
                    response["Location"],
                    reverse("task_detail", args=[self.task.pk]),
                )

        edit_url = reverse(
            "completion_edit",
            args=[self.task.pk, self.completion.pk],
        )
        for index, bad_next in enumerate(malicious_values):
            day = self.today - timedelta(days=30 + index)
            with self.subTest(url="edit", next=bad_next):
                response = self.client.post(
                    edit_url,
                    {
                        "completed_on": day.isoformat(),
                        "attributed_to": "",
                        "next": bad_next,
                    },
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(
                    response["Location"],
                    reverse("task_detail", args=[self.task.pk]),
                )

        for index, bad_next in enumerate(malicious_values):
            new_day = self.today - timedelta(days=50 + index)
            self.client.post(
                edit_url,
                {
                    "completed_on": new_day.isoformat(),
                    "attributed_to": "",
                },
            )
            revision = (
                CompletionRevision.objects.filter(
                    completion=self.completion,
                    undone_at__isnull=True,
                )
                .order_by("-created_at", "-pk")
                .first()
            )
            with self.subTest(url="undo", next=bad_next):
                response = self.client.post(
                    reverse(
                        "completion_undo",
                        args=[self.task.pk, self.completion.pk, revision.pk],
                    ),
                    {"next": bad_next},
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(
                    response["Location"],
                    reverse("task_detail", args=[self.task.pk]),
                )

    def test_task_edit_preserves_safe_next_and_rejects_malicious_next(self):
        detail = self.client.get(
            reverse("task_detail", args=[self.task.pk]),
            {"next": "/calendar/?month=2026-01"},
        )
        self.assertContains(
            detail,
            f'{reverse("task_edit", args=[self.task.pk])}?next=/calendar/%3Fmonth%3D2026-01',
        )
        edit_url = reverse("task_edit", args=[self.task.pk])
        get_response = self.client.get(
            edit_url,
            {"next": "/calendar/?month=2026-01"},
        )
        self.assertEqual(get_response.status_code, 200)
        self.assertContains(
            get_response,
            '<input type="hidden" name="next" value="/calendar/?month=2026-01">',
        )
        self.assertContains(get_response, 'href="/calendar/?month=2026-01"')

        save_response = self.client.post(
            edit_url,
            {
                "name": "Updated care",
                "target_interval_days": "5",
                "category_label": "",
                "subcategory_label": "",
                "next": "/calendar/?month=2026-01",
            },
        )
        self.assertEqual(save_response.status_code, 302)
        self.assertEqual(save_response["Location"], "/calendar/?month=2026-01")

        bad_response = self.client.post(
            edit_url,
            {
                "name": "Updated care",
                "target_interval_days": "5",
                "category_label": "",
                "subcategory_label": "",
                "next": "foo",
            },
        )
        self.assertEqual(bad_response.status_code, 302)
        self.assertEqual(
            bad_response["Location"],
            reverse("schedule"),
        )

    def test_completion_form_preserves_next_on_error_and_cancel(self):
        response = self.client.post(
            reverse("completion_create", args=[self.task.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": "",
                "next": "/calendar/?month=2026-01",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<input type="hidden" name="next" value="/calendar/?month=2026-01">',
        )
        self.assertContains(response, 'href="/calendar/?month=2026-01"')
        self.assertContains(response, 'id="id_completed_on_error"')


class CalendarSlice2Tests(Slice2BaseTestCase):
    def test_subcategory_filter_marks_only_one_current_filter(self):
        root = TaskCategory.resolve(self.household, "Dogs", None)
        subcategory = TaskCategory.resolve(self.household, "Dogs", "Bath")
        self.task.category = subcategory
        self.task.save(update_fields=("category",))
        response = self.client.get(
            reverse("calendar"),
            {"category": root.pk, "subcategory": subcategory.pk},
        )
        self.assertEqual(response.status_code, 200)
        root_link = next(
            link for link in response.context["category_links"] if link["label"] == "Dogs"
        )
        sub_link = next(
            link
            for link in response.context["subcategory_links"]
            if link["label"] == "Bath"
        )
        self.assertFalse(root_link["selected"])
        self.assertTrue(sub_link["selected"])
        html = response.content.decode()
        self.assertEqual(html.count('aria-current="true"'), 1)

    def test_task_filter_precedence_keeps_single_aria_current(self):
        root = TaskCategory.resolve(self.household, "Dogs", None)
        subcategory = TaskCategory.resolve(self.household, "Dogs", "Bath")
        self.task.category = subcategory
        self.task.save(update_fields=("category",))
        for params in (
            {"task": self.task.pk, "category": root.pk},
            {"task": self.task.pk, "subcategory": subcategory.pk},
            {"task": self.task.pk, "category": root.pk, "subcategory": subcategory.pk},
        ):
            with self.subTest(params=params):
                response = self.client.get(reverse("calendar"), params)
                self.assertEqual(response.status_code, 200)
                task_link = next(
                    link
                    for link in response.context["task_links"]
                    if link["label"] == self.task.name
                )
                self.assertTrue(task_link["selected"])
                self.assertTrue(
                    all(
                        not link["selected"]
                        for link in response.context["category_links"]
                    )
                )
                self.assertTrue(
                    all(
                        not link["selected"]
                        for link in response.context["subcategory_links"]
                    )
                )
                html = response.content.decode()
                self.assertEqual(html.count('aria-current="true"'), 1)

    def test_undated_empty_notes_clear_filter_and_calendar_next(self):
        self.task.delete()
        response = self.client.get(reverse("calendar"))
        self.assertContains(response, "No active tasks yet.")
        self.assertNotContains(response, "Clear filter")

        dated = Task.objects.create(
            household=self.household,
            name="Dated care",
            target_interval_days=5,
        )
        Completion.objects.create(task=dated, completed_on=self.today)
        unfiltered = self.client.get(reverse("calendar"))
        self.assertContains(unfiltered, "Every active task has a scheduled or suggested date.")
        self.assertNotContains(unfiltered, "Clear filter")

        filtered = self.client.get(reverse("calendar"), {"task": dated.pk})
        self.assertContains(filtered, "No undated tasks match this filter.")
        self.assertContains(filtered, "Clear filter")
        self.assertContains(filtered, f'href="{reverse("task_detail", args=[dated.pk])}?next=')
        self.assertIn("calendar_next", filtered.context)
        self.assertIn("task=", filtered.context["calendar_next"])
        self.assertContains(
            filtered,
            f"?next={quote(filtered.context['calendar_next'], safe='/')}",
        )


class CalendarNextDatesTests(Slice2BaseTestCase):
    def create_dated_task(
        self,
        name,
        interval,
        completed_on=None,
        category=None,
        archived=False,
    ):
        task = Task.objects.create(
            household=self.household,
            name=name,
            target_interval_days=interval,
            category=category,
        )
        Completion.objects.create(
            task=task,
            completed_on=completed_on or self.today,
        )
        if archived:
            task.archived_at = timezone.now()
            task.save(update_fields=("archived_at",))
        return task

    def test_next_dates_shows_three_upcoming_and_excludes_archived(self):
        ten = self.create_dated_task("Ten day", 10)
        twenty = self.create_dated_task("Twenty day", 20)
        ninety = self.create_dated_task("Ninety day", 90)
        self.create_dated_task("Long day", 150)
        self.create_dated_task("Archived care", 1, archived=True)
        self.create_dated_task(
            "Past care",
            5,
            completed_on=self.today - timedelta(days=10),
        )

        response = self.client.get(reverse("calendar"))
        self.assertEqual(response.status_code, 200)
        next_dates = response.context["next_dates"]
        expected_dates = [
            self.today + timedelta(days=10),
            self.today + timedelta(days=20),
            self.today + timedelta(days=90),
        ]
        self.assertEqual([entry["date"] for entry in next_dates], expected_dates)
        self.assertEqual(
            [
                [entry["task"].pk for entry in next_date["entries"]]
                for next_date in next_dates
            ],
            [[ten.pk], [twenty.pk], [ninety.pk]],
        )
        html = response.content.decode()
        self.assertIn('aria-labelledby="next-dates-title"', html)
        self.assertIn('id="next-dates-title"', html)
        self.assertIn("Upcoming dates", html)
        self.assertIn("not deadlines", html)
        self.assertIn(f'{reverse("task_detail", args=[ten.pk])}?next=', html)

    def test_next_dates_respect_active_task_and_category_filters(self):
        root = TaskCategory.resolve(self.household, "Dogs", None)
        subcategory = TaskCategory.resolve(self.household, "Dogs", "Bath")
        dog = self.create_dated_task("Dog bath", 10, category=subcategory)
        self.create_dated_task("Cat feed", 5)
        self.create_dated_task(
            "Archived dog",
            1,
            category=subcategory,
            archived=True,
        )

        cases = [
            ({"category": root.pk}, [dog.pk]),
            (
                {"category": root.pk, "subcategory": subcategory.pk},
                [dog.pk],
            ),
            ({"task": dog.pk}, [dog.pk]),
        ]
        for params, expected_pks in cases:
            with self.subTest(params=params):
                response = self.client.get(reverse("calendar"), params)
                next_dates = response.context["next_dates"]
                self.assertEqual(
                    [
                        entry["task"].pk
                        for next_date in next_dates
                        for entry in next_date["entries"]
                    ],
                    expected_pks,
                )

        cat = Task.objects.get(household=self.household, name="Cat feed")
        response = self.client.get(reverse("calendar"), {"task": cat.pk})
        self.assertEqual(
            [
                entry["task"].pk
                for next_date in response.context["next_dates"]
                for entry in next_date["entries"]
            ],
            [cat.pk],
        )

    def test_jump_url_respects_filters_and_month_boundaries(self):
        root = TaskCategory.resolve(self.household, "Dogs", None)
        self.create_dated_task("Dog ten", 10, category=root)
        self.create_dated_task("Other five", 5)

        previous_month = (self.today.replace(day=1) - timedelta(days=1)).replace(
            day=1
        )
        target_month = (self.today + timedelta(days=10)).replace(day=1)
        response = self.client.get(
            reverse("calendar"),
            {
                "month": previous_month.strftime("%Y-%m"),
                "category": root.pk,
            },
        )
        self.assertEqual(response.context["jump_month"], target_month)
        self.assertEqual(
            response.context["jump_url"],
            f"?month={target_month.strftime('%Y-%m')}&category={root.pk}",
        )
        self.assertContains(response, f"Jump to {target_month.strftime('%B %Y')}")
        self.assertContains(response, 'class="calendar-jump"')

        target_response = self.client.get(
            reverse("calendar"),
            {
                "month": target_month.strftime("%Y-%m"),
                "category": root.pk,
            },
        )
        self.assertTrue(target_response.context["days"])
        self.assertIsNone(target_response.context["jump_url"])
        self.assertNotContains(target_response, 'class="calendar-jump"')

        far_month = (self.today + timedelta(days=400)).replace(day=1)
        far_response = self.client.get(
            reverse("calendar"),
            {
                "month": far_month.strftime("%Y-%m"),
                "category": root.pk,
            },
        )
        self.assertFalse(far_response.context["days"])
        self.assertIsNone(far_response.context["jump_url"])
        self.assertNotContains(far_response, 'class="calendar-jump"')

    def test_next_dates_groups_same_date_and_handles_today_boundary(self):
        alpha = self.create_dated_task("Alpha", 5)
        beta = self.create_dated_task("beta", 5)
        today_task = self.create_dated_task(
            "Today care",
            5,
            completed_on=self.today - timedelta(days=5),
        )
        self.create_dated_task(
            "Yesterday care",
            5,
            completed_on=self.today - timedelta(days=6),
        )

        response = self.client.get(reverse("calendar"))
        next_dates = response.context["next_dates"]
        self.assertEqual(
            [entry["date"] for entry in next_dates],
            [self.today, self.today + timedelta(days=5)],
        )
        self.assertEqual(
            [entry["task"].pk for entry in next_dates[0]["entries"]],
            [today_task.pk],
        )
        self.assertEqual(
            [entry["task"].pk for entry in next_dates[1]["entries"]],
            [alpha.pk, beta.pk],
        )
        self.assertEqual(
            [entry["task"].name for entry in next_dates[1]["entries"]],
            ["Alpha", "beta"],
        )

    def test_next_dates_heading_includes_year_only_for_other_year(self):
        self.create_dated_task(
            "Same year care",
            1,
            completed_on=self.today - timedelta(days=1),
        )
        next_year_date = date(self.today.year + 1, 1, 15)
        self.create_dated_task(
            "Next year care",
            (next_year_date - self.today).days,
        )

        response = self.client.get(reverse("calendar"))
        html = response.content.decode()
        self.assertEqual(response.context["today"], self.today)
        self.assertIn(
            f'<time datetime="{self.today.isoformat()}">'
            f'{format_date(self.today, "D, M j")}</time>',
            html,
        )
        self.assertIn(
            f'<time datetime="{next_year_date.isoformat()}">'
            f'{format_date(next_year_date, "D, M j, Y")}</time>',
            html,
        )

    def test_jump_offers_month_for_fourth_upcoming_date(self):
        for name, offset in (
            ("One", 1),
            ("Two", 35),
            ("Three", 70),
            ("Four", 140),
        ):
            self.create_dated_task(name, offset)

        fourth_date = self.today + timedelta(days=140)
        target_month = fourth_date.replace(day=1)
        selected_month = (target_month - timedelta(days=1)).replace(day=1)
        response = self.client.get(
            reverse("calendar"),
            {"month": selected_month.strftime("%Y-%m")},
        )
        self.assertEqual(len(response.context["next_dates"]), 3)
        self.assertFalse(response.context["days"])
        self.assertEqual(response.context["jump_month"], target_month)
        self.assertEqual(
            response.context["jump_url"],
            f"?month={target_month.strftime('%Y-%m')}",
        )
        self.assertContains(
            response,
            f"Jump to {target_month.strftime('%B %Y')}",
        )

    def test_jump_month_handles_year_boundary(self):
        target = date(self.today.year + 1, 1, 15)
        interval = (target - self.today).days
        task = self.create_dated_task("New year care", interval)
        self.assertEqual(interval, task.target_interval_days)

        candidates = [
            date(self.today.year, month, 1) for month in (10, 11, 12)
        ]
        selected_month = next(
            month
            for month in candidates
            if month.strftime("%Y-%m") != self.today.strftime("%Y-%m")
        )
        response = self.client.get(
            reverse("calendar"),
            {"month": selected_month.strftime("%Y-%m")},
        )
        self.assertEqual(response.context["jump_month"], target.replace(day=1))
        self.assertEqual(
            response.context["jump_url"],
            f"?month={target.strftime('%Y-%m')}",
        )
        self.assertContains(
            response,
            f"Jump to {target.strftime('%B %Y')}",
        )

    def test_calendar_query_pads_small_years(self):
        month = date(999, 12, 1)
        self.assertEqual(calendar_query(month), "?month=0999-12")
        self.assertEqual(month_from_query("0999-12", self.today), month)

        response = self.client.get(reverse("calendar"), {"month": "0999-12"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_month"], month)
        self.assertEqual(response.context["previous_month_url"], "?month=0999-11")
        self.assertEqual(response.context["next_month_url"], "?month=1000-01")


class CrossHouseholdAuthorizationTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.other_user = User.objects.create_user(
            username="other-household-member",
            password="Other-pass-42!",
        )
        self.other_household = Household.objects.create()
        self.other_membership = Membership.objects.create(
            user=self.other_user,
            household=self.other_household,
        )
        self.other_task = Task.objects.create(
            household=self.other_household,
            name="Other care",
            target_interval_days=5,
        )
        self.other_archived_task = Task.objects.create(
            household=self.other_household,
            name="Other archived care",
            archived_at=timezone.now(),
        )
        self.other_completion = Completion.objects.create(
            task=self.other_task,
            completed_on=self.today,
        )
        self.client.force_login(self.other_user)
        self.client.post(
            reverse(
                "completion_edit",
                args=[self.other_task.pk, self.other_completion.pk],
            ),
            {"completed_on": (self.today - timedelta(days=1)).isoformat(), "attributed_to": ""},
        )
        self.other_completion.refresh_from_db()
        self.other_revision = CompletionRevision.objects.get(
            completion=self.other_completion
        )
        self.other_invitation = Invitation.objects.create(
            household=self.other_household,
            created_by=self.other_user,
            token_digest=hashlib.sha256(b"other-invite-token").hexdigest(),
            expires_at=timezone.now() + timedelta(days=7),
        )
        self.client.force_login(self.user)

    def test_foreign_task_and_completion_ids_return_404_without_mutation(self):
        self.assertEqual(
            self.client.get(
                reverse("task_detail", args=[self.other_task.pk])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                reverse("task_edit", args=[self.other_task.pk])
            ).status_code,
            404,
        )
        edit_response = self.client.post(
            reverse("task_edit", args=[self.other_task.pk]),
            {"name": "Hijacked task", "target_interval_days": "3"},
        )
        self.assertEqual(edit_response.status_code, 404)
        self.other_task.refresh_from_db()
        self.assertEqual(self.other_task.name, "Other care")
        self.assertEqual(self.other_task.target_interval_days, 5)

        archive_response = self.client.post(
            reverse("task_archive", args=[self.other_task.pk])
        )
        self.assertEqual(archive_response.status_code, 404)
        self.other_task.refresh_from_db()
        self.assertIsNone(self.other_task.archived_at)

        restore_response = self.client.post(
            reverse("task_restore", args=[self.other_archived_task.pk])
        )
        self.assertEqual(restore_response.status_code, 404)
        self.other_archived_task.refresh_from_db()
        self.assertIsNotNone(self.other_archived_task.archived_at)

        original_completion_date = self.other_completion.completed_on
        revision_count = CompletionRevision.objects.filter(
            completion=self.other_completion
        ).count()
        edit_url = reverse(
            "completion_edit",
            args=[self.other_task.pk, self.other_completion.pk],
        )
        self.assertEqual(self.client.get(edit_url).status_code, 404)
        completion_edit_response = self.client.post(
            edit_url,
            {
                "completed_on": (self.today - timedelta(days=2)).isoformat(),
                "attributed_to": "",
            },
        )
        self.assertEqual(completion_edit_response.status_code, 404)
        self.other_completion.refresh_from_db()
        self.assertEqual(self.other_completion.completed_on, original_completion_date)
        self.assertEqual(
            CompletionRevision.objects.filter(
                completion=self.other_completion
            ).count(),
            revision_count,
        )

        undo_response = self.client.post(
            reverse(
                "completion_undo",
                args=[
                    self.other_task.pk,
                    self.other_completion.pk,
                    self.other_revision.pk,
                ],
            )
        )
        self.assertEqual(undo_response.status_code, 404)
        self.other_revision.refresh_from_db()
        self.assertIsNone(self.other_revision.undone_at)

    def test_foreign_invitation_and_membership_ids_return_404_without_mutation(self):
        revoke_response = self.client.post(
            reverse("invitation_revoke", args=[self.other_invitation.pk])
        )
        self.assertEqual(revoke_response.status_code, 404)
        self.other_invitation.refresh_from_db()
        self.assertIsNone(self.other_invitation.revoked_at)

        remove_response = self.client.post(
            reverse("member_remove", args=[self.other_membership.pk])
        )
        self.assertEqual(remove_response.status_code, 404)
        self.assertTrue(
            Membership.objects.filter(pk=self.other_membership.pk).exists()
        )


class FormErrorAndCopyTests(Slice2BaseTestCase):
    def test_signup_error_field_gets_error_id_in_describedby(self):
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
        self.assertIn('id="id_password2_error"', html)
        self.assertRegex(
            html,
            r'aria-describedby="id_password2_helptext id_password2_error"',
        )
        self.assertIn('id="id_password1_helptext"', html)

    def test_copy_pass_for_history_and_forms(self):
        schedule = self.client.get(reverse("schedule"))
        self.assertNotContains(schedule, "Not enough history")
        self.assertNotContains(schedule, "Not enough history (0 dates)")
        self.assertContains(schedule, "No target interval")
        detail = self.client.get(reverse("task_detail", args=[self.task.pk]))
        self.assertContains(detail, "Not enough history")
        self.assertNotContains(detail, "Not enough history (0 dates)")

        self.task.delete()
        empty_schedule = self.client.get(reverse("schedule"))
        self.assertContains(empty_schedule, "Invite a household member")
        self.assertContains(empty_schedule, reverse("household_members"))

        members = self.client.post(reverse("invitation_create"), follow=True)
        self.assertContains(
            members,
            "Copy it now — it won't be shown again after you leave this page.",
        )
        self.assertContains(members, "expires in seven days")

    def test_manifest_and_offline_page_slice2_metadata(self):
        manifest_path = (
            Path(__file__).resolve().parents[2]
            / "static"
            / "households"
            / "manifest.json"
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["id"], "/")
        self.assertEqual(manifest["lang"], "en")
        self.assertEqual(manifest["dir"], "ltr")

        offline = self.client.get(reverse("offline"))
        self.assertContains(offline, "viewport-fit=cover")
        self.assertContains(offline, "data-offline-state")
        self.assertContains(offline, "data-offline-retry")
        self.assertContains(offline, "Try again")
        self.assertContains(offline, "households/app.js")
        self.assertNotContains(offline, "csrfmiddlewaretoken")

        schedule = self.client.get(reverse("schedule"))
        self.assertContains(schedule, "viewport-fit=cover")
        self.assertContains(schedule, 'class="primary-nav"')
        self.assertContains(schedule, 'class="mobile-nav"')
        self.assertContains(schedule, 'aria-label="Primary"')
        self.assertContains(schedule, 'aria-label="Primary mobile"')
        self.client.logout()
        signup = self.client.get(reverse("signup"))
        self.assertContains(signup, "viewport-fit=cover")

    def test_add_error_syncs_aria_invalid_and_describedby(self):
        from households.forms import CompletionForm

        form = CompletionForm(
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
            },
            task=self.task,
            household=self.household,
            current_user=self.user,
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn("aria-invalid", form.fields["completed_on"].widget.attrs)
        form.add_error("completed_on", "A completion already exists on this date.")
        self.assertEqual(
            form.fields["completed_on"].widget.attrs["aria-invalid"],
            "true",
        )
        self.assertEqual(
            form.fields["completed_on"].widget.attrs["aria-describedby"],
            "id_completed_on_error",
        )

    def test_service_worker_cache_version_bumped(self):
        response = self.client.get("/service-worker.js")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("homecycle-static-v6", body)
        self.assertNotIn("homecycle-static-v5", body)
        self.assertIn("/static/households/theme.js", body)
        self.assertIn("instrument-sans-latin-wght.woff2", body)
        self.assertIn("instrument-sans-latin-ext-wght.woff2", body)

    def test_client_script_and_css_slice2_hooks(self):
        static_dir = Path(__file__).resolve().parents[2] / "static" / "households"
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")
        self.assertIn("retryButton.addEventListener", app_js)
        self.assertIn('window.addEventListener("online"', app_js)
        self.assertIn('window.location.pathname === "/offline/"', app_js)
        self.assertIn('window.location.assign("/")', app_js)
        self.assertIn('filters.dataset.filterActive === "true"', app_js)
        app_css = (static_dir / "app.css").read_text(encoding="utf-8")
        self.assertIn("@media (any-pointer: coarse)", app_css)
        self.assertNotIn("@media (pointer: coarse)", app_css)


class QuickLogTests(Slice2BaseTestCase):
    def test_schedule_quick_log_form_has_csrf_today_user_and_next(self):
        response = self.client.get(reverse("schedule"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertContains(response, "Log done today")
        self.assertContains(response, "Log another date")
        self.assertContains(response, "View history")
        self.assertNotContains(response, "Another date")
        self.assertContains(response, reverse("completion_create", args=[self.task.pk]))
        self.assertContains(response, "csrfmiddlewaretoken")
        self.assertContains(response, f'name="completed_on" value="{self.today.isoformat()}"')
        self.assertContains(response, f'name="attributed_to" value="{self.user.pk}"')
        self.assertContains(response, 'name="log_today" value="1"')
        self.assertContains(response, 'name="next" value="/"')
        self.assertNotIn("Log earlier date", html)
        self.assertNotContains(response, "Archive task")
        self.assertNotContains(response, "Edit task")
        self.assertContains(response, f'href="{reverse("task_detail", args=[self.task.pk])}?next=/"')

    def test_quick_log_posts_today_and_preserves_schedule_next(self):
        response = self.client.post(
            reverse("completion_create", args=[self.task.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next": "/",
            },
        )
        self.assertRedirects(response, "/")
        completion = Completion.objects.get(task=self.task)
        self.assertEqual(completion.completed_on, self.today)
        self.assertEqual(completion.attributed_to, self.user)

        schedule = self.client.get(reverse("schedule"))
        self.assertContains(schedule, "Done today")
        self.assertContains(schedule, "View history")
        self.assertContains(schedule, "Log another date")
        html = schedule.content.decode()
        card = html.split('class="task-card is-done-today"', 1)[1].split(
            "</article>", 1
        )[0]
        self.assertIn('class="card-action-link"', card)
        self.assertIn('aria-label="Log another date for Care"', card)
        self.assertIn('aria-label="View history for Care"', card)
        self.assertNotIn(
            "button-primary", card.split('class="task-actions"', 1)[1]
        )
        self.assertNotContains(schedule, "Log done today")
        self.assertNotContains(schedule, "Archive task")
        self.assertNotContains(schedule, "Edit task")
        detail = self.client.get(reverse("task_detail", args=[self.task.pk]))
        self.assertContains(detail, "Archive task")
        self.assertContains(detail, '<section class="task-lifecycle"')
        self.assertContains(detail, '<details class="archive-confirm">')
        self.assertContains(detail, "Archive Care?")
        self.assertContains(detail, "Confirm archive")
        self.assertNotContains(detail, "data-confirm=")
        self.assertContains(detail, "button-quiet button-danger")

    def test_quick_log_validation_rejects_bad_dates_users_and_tasks(self):
        create_url = reverse("completion_create", args=[self.task.pk])
        future = self.today + timedelta(days=1)
        future_response = self.client.post(
            create_url,
            {
                "completed_on": future.isoformat(),
                "attributed_to": str(self.user.pk),
                "next": "/",
            },
        )
        self.assertEqual(future_response.status_code, 200)
        self.assertContains(future_response, "Completion date cannot be in the future.")
        self.assertFalse(Completion.objects.exists())

        outsider = User.objects.create_user(
            username="outsider",
            password="Outsider-pass-42!",
        )
        outsider_response = self.client.post(
            create_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(outsider.pk),
                "next": "/",
            },
        )
        self.assertEqual(outsider_response.status_code, 200)
        self.assertIn("attributed_to", outsider_response.context["form"].errors)
        self.assertFalse(Completion.objects.exists())

        self.task.archived_at = timezone.now()
        self.task.save(update_fields=("archived_at",))
        archived_response = self.client.post(
            create_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next": "/",
            },
        )
        self.assertEqual(archived_response.status_code, 404)
        self.assertFalse(Completion.objects.exists())

        other_household = Household.objects.create()
        other_task = Task.objects.create(
            household=other_household,
            name="Other household task",
        )
        other_response = self.client.post(
            reverse("completion_create", args=[other_task.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next": "/",
            },
        )
        self.assertEqual(other_response.status_code, 404)
        self.assertFalse(Completion.objects.exists())

    def test_quick_log_stale_tab_uses_server_today(self):
        from unittest.mock import patch

        tomorrow = self.today + timedelta(days=1)
        with patch("django.utils.timezone.localdate", return_value=tomorrow):
            response = self.client.post(
                reverse("completion_create", args=[self.task.pk]),
                {
                    "completed_on": self.today.isoformat(),
                    "attributed_to": str(self.user.pk),
                    "log_today": "1",
                    "next": "/",
                },
            )
        self.assertRedirects(response, "/")
        completion = Completion.objects.get(task=self.task)
        self.assertEqual(completion.completed_on, tomorrow)

    def test_quick_log_duplicate_returns_form_feedback_and_next(self):
        Completion.objects.create(
            task=self.task,
            completed_on=self.today,
            attributed_to=self.user,
        )
        response = self.client.post(
            reverse("completion_create", args=[self.task.pk]),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next": "/",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A completion already exists on this date.")
        self.assertContains(response, 'name="next" value="/"')
        self.assertContains(response, 'id="id_completed_on_error"')
        self.assertEqual(self.task.completions.count(), 1)


class TaskSummaryNextDateTests(Slice2BaseTestCase):
    def test_add_task_summary_accepts_plain_dates_and_completion_iterables(self):
        interval = Task.objects.create(
            household=self.household,
            name="Maki bath",
            target_interval_days=7,
        )
        add_task_summary(
            interval,
            [self.today - timedelta(days=10), self.today - timedelta(days=3)],
        )
        self.assertEqual(interval.completion_date_count, 2)
        self.assertEqual(interval.last_completed_on, self.today - timedelta(days=3))
        self.assertIsNone(interval.latest_completion)
        self.assertEqual(interval.suggested_date, self.today + timedelta(days=4))
        self.assertIsNone(interval.scheduled_next_date)
        self.assertEqual(interval.upcoming_date, self.today + timedelta(days=4))
        self.assertEqual(interval.upcoming_date_kind, "suggested")

        completion = Completion.objects.create(
            task=interval,
            completed_on=self.today - timedelta(days=3),
            next_date=self.today + timedelta(days=1),
        )
        add_task_summary(interval, [completion])
        self.assertEqual(interval.latest_completion, completion)
        self.assertIsNone(interval.scheduled_next_date)
        self.assertEqual(interval.suggested_date, self.today + timedelta(days=4))
        self.assertEqual(interval.upcoming_date_kind, "suggested")

        next_task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        scheduled = Completion.objects.create(
            task=next_task,
            completed_on=self.today - timedelta(days=5),
            next_date=self.today + timedelta(days=3),
        )
        add_task_summary(next_task, [scheduled])
        self.assertIsNone(next_task.suggested_date)
        self.assertEqual(
            next_task.scheduled_next_date,
            self.today + timedelta(days=3),
        )
        self.assertEqual(
            next_task.upcoming_date,
            self.today + timedelta(days=3),
        )
        self.assertEqual(next_task.upcoming_date_kind, "scheduled")
        self.assertEqual(next_task.latest_completion, scheduled)

        maximum = Completion.objects.create(
            task=next_task,
            completed_on=self.today - timedelta(days=4),
            next_date=date.max,
        )
        add_task_summary(next_task, list(next_task.completions.all()))
        self.assertEqual(next_task.scheduled_next_date, date.max)
        self.assertEqual(next_task.upcoming_date, date.max)
        self.assertIsNone(next_task.suggested_date)
        self.assertEqual(next_task.latest_completion, maximum)

    def test_latest_completion_blank_clears_plan_and_backdated_keeps_newer_plan(self):
        task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        older = self.today - timedelta(days=5)
        completion = Completion.objects.create(
            task=task,
            completed_on=older,
            next_date=self.today + timedelta(days=2),
        )
        add_task_summary(task, task.completions.all())
        self.assertEqual(task.scheduled_next_date, self.today + timedelta(days=2))

        latest = Completion.objects.create(
            task=task,
            completed_on=self.today - timedelta(days=1),
            next_date=None,
        )
        add_task_summary(task, task.completions.all())
        self.assertEqual(task.latest_completion, latest)
        self.assertIsNone(task.scheduled_next_date)
        self.assertIsNone(task.upcoming_date)
        self.assertIsNone(task.upcoming_date_kind)

        backdated = Completion.objects.create(
            task=task,
            completed_on=self.today - timedelta(days=3),
            next_date=self.today + timedelta(days=9),
        )
        add_task_summary(task, task.completions.all())
        self.assertEqual(task.latest_completion, latest)
        self.assertIsNone(task.scheduled_next_date)

        Completion.objects.filter(pk=latest.pk).update(next_date=self.today + timedelta(days=4))
        add_task_summary(task, task.completions.all())
        self.assertEqual(task.scheduled_next_date, self.today + timedelta(days=4))
        self.assertEqual(backdated.next_date, self.today + timedelta(days=9))

    def test_editing_older_completion_changes_plan_only_when_it_becomes_latest(self):
        task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        older = Completion.objects.create(
            task=task,
            completed_on=self.today - timedelta(days=10),
            next_date=self.today + timedelta(days=4),
        )
        newer = Completion.objects.create(
            task=task,
            completed_on=self.today - timedelta(days=5),
            next_date=self.today + timedelta(days=8),
        )
        edit_older_url = reverse(
            "completion_edit", args=[task.pk, older.pk]
        )
        self.client.post(
            edit_older_url,
            {
                "completed_on": (self.today - timedelta(days=8)).isoformat(),
                "attributed_to": "",
                "next_date": (self.today + timedelta(days=1)).isoformat(),
            },
        )
        add_task_summary(task, task.completions.all())
        self.assertEqual(task.latest_completion, newer)
        self.assertEqual(task.scheduled_next_date, self.today + timedelta(days=8))

        self.client.post(
            edit_older_url,
            {
                "completed_on": (self.today - timedelta(days=2)).isoformat(),
                "attributed_to": "",
                "next_date": (self.today + timedelta(days=2)).isoformat(),
            },
        )
        older.refresh_from_db()
        newer.refresh_from_db()
        add_task_summary(task, task.completions.all())
        self.assertGreater(older.completed_on, newer.completed_on)
        self.assertEqual(task.latest_completion, older)
        self.assertEqual(task.scheduled_next_date, self.today + timedelta(days=2))


class CompletionFormNextDateTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.next_task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        self.create_url = reverse("completion_create", args=[self.next_task.pk])

    def test_next_date_field_shown_accessibly_for_next_date_task_and_absent_for_interval(self):
        response = self.client.get(self.create_url)
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertTrue(form.show_next_date)
        self.assertIn("next_date", form.fields)
        self.assertEqual(
            list(form.fields),
            ["completed_on", "attributed_to", "next_date", "note"],
        )
        html = response.content.decode()
        self.assertIn('<label for="id_next_date">Next date (optional)</label>', html)
        self.assertIn('id="id_next_date_helptext"', html)
        self.assertIn(
            "Optional follow-up or appointment date if you already know it.",
            html,
        )
        self.assertIn(
            "Record the date this task was done, who did it, an optional next date, and an optional note to remember context.",
            html,
        )
        next_field_row = html.split('<label for="id_next_date">', 1)[1].split(
            "</div>", 1
        )[0]
        self.assertNotIn("required-mark", next_field_row)
        next_input = html.split('name="next_date"', 1)[1].split(">", 1)[0]
        self.assertNotIn("max=", next_input)
        self.assertNotIn("min=", next_input)
        self.assertLess(
            html.index('id="id_completed_on"'),
            html.index('id="id_next_date"'),
        )
        self.assertLess(
            html.index('id="id_next_date"'),
            html.index('id="id_note"'),
        )

        interval_create_url = reverse("completion_create", args=[self.task.pk])
        interval_response = self.client.get(interval_create_url)
        interval_form = interval_response.context["form"]
        self.assertFalse(interval_form.show_next_date)
        self.assertNotIn("next_date", interval_form.fields)
        interval_html = interval_response.content.decode()
        self.assertNotIn("Next date (optional)", interval_html)
        self.assertNotIn('name="next_date"', interval_html)
        self.assertIn(
            "Record the date this task was done, who did it, and an optional note to remember context.",
            interval_html,
        )
        injected = self.client.post(
            interval_create_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": (self.today + timedelta(days=5)).isoformat(),
            },
        )
        self.assertEqual(injected.status_code, 302)
        completion = Completion.objects.get(task=self.task)
        self.assertIsNone(completion.next_date)

    def test_next_date_validation_rejects_before_completed_on_and_allows_backdated(self):
        completed_on = self.today - timedelta(days=5)
        invalid_next = completed_on - timedelta(days=1)
        response = self.client.post(
            self.create_url,
            {
                "completed_on": completed_on.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": invalid_next.isoformat(),
                "note": "Should not save",
            },
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors["next_date"],
            ["Next date cannot be before the completion date."],
        )
        self.assertFalse(Completion.objects.filter(task=self.next_task).exists())
        html = response.content.decode()
        self.assertIn(
            'aria-describedby="id_next_date_helptext id_next_date_error"',
            html,
        )
        self.assertRegex(
            html,
            r'<input[^>]*name="next_date"[^>]*aria-invalid="true"',
        )
        self.assertLess(
            html.index('id="id_next_date_error"'),
            html.index('id="id_next_date_helptext"'),
        )

        overdue_completed = self.today - timedelta(days=10)
        overdue_next = self.today - timedelta(days=2)
        overdue_response = self.client.post(
            self.create_url,
            {
                "completed_on": overdue_completed.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": overdue_next.isoformat(),
                "note": "Backdated checkup\nnext visit scheduled",
                "next": "/calendar/?month=2026-01",
            },
        )
        self.assertRedirects(overdue_response, "/calendar/?month=2026-01")
        saved = Completion.objects.get(
            task=self.next_task,
            completed_on=overdue_completed,
        )
        self.assertEqual(saved.next_date, overdue_next)
        self.assertEqual(saved.attributed_to, self.user)
        self.assertEqual(saved.note, "Backdated checkup\nnext visit scheduled")

        equal_response = self.client.post(
            self.create_url,
            {
                "completed_on": (self.today - timedelta(days=1)).isoformat(),
                "attributed_to": "",
                "next_date": (self.today - timedelta(days=1)).isoformat(),
            },
        )
        self.assertEqual(equal_response.status_code, 302)
        self.assertEqual(
            Completion.objects.get(
                task=self.next_task,
                completed_on=self.today - timedelta(days=1),
            ).next_date,
            self.today - timedelta(days=1),
        )

        max_response = self.client.post(
            self.create_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": "",
                "next_date": date.max.isoformat(),
            },
        )
        self.assertEqual(max_response.status_code, 302)
        maximum = Completion.objects.get(
            task=self.next_task,
            completed_on=self.today,
        )
        self.assertEqual(maximum.next_date, date.max)

    def test_switched_back_interval_edit_shows_preserved_next_date_and_validates(self):
        interval_task = Task.objects.create(
            household=self.household,
            name="Maki bath",
            target_interval_days=7,
        )
        completion = Completion.objects.create(
            task=interval_task,
            completed_on=self.today - timedelta(days=5),
            next_date=self.today - timedelta(days=2),
        )
        edit_url = reverse(
            "completion_edit", args=[interval_task.pk, completion.pk]
        )
        response = self.client.get(edit_url)
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertTrue(form.show_next_date)
        self.assertIn("next_date", form.fields)
        self.assertEqual(
            form.fields["next_date"].help_text,
            "Previously recorded next date. You can clear or adjust it while this task uses interval scheduling.",
        )
        self.assertEqual(
            response.context["page_title"],
            "Correct completion",
        )
        self.assertIn(
            "Adjust the date, attribution, next date, or note for this completion.",
            response.content.decode(),
        )

        invalid = self.client.post(
            edit_url,
            {
                "completed_on": (self.today - timedelta(days=1)).isoformat(),
                "attributed_to": "",
                "next_date": (self.today - timedelta(days=2)).isoformat(),
                "note": "",
            },
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(
            invalid.context["form"].errors["next_date"],
            ["Next date cannot be before the completion date."],
        )
        completion.refresh_from_db()
        self.assertEqual(completion.completed_on, self.today - timedelta(days=5))
        self.assertEqual(completion.next_date, self.today - timedelta(days=2))

        cleared = self.client.post(
            edit_url,
            {
                "completed_on": (self.today - timedelta(days=1)).isoformat(),
                "attributed_to": "",
                "next_date": "",
                "note": "",
            },
        )
        self.assertEqual(cleared.status_code, 302)
        completion.refresh_from_db()
        self.assertEqual(completion.completed_on, self.today - timedelta(days=1))
        self.assertIsNone(completion.next_date)
        hidden = self.client.get(edit_url)
        self.assertFalse(hidden.context["form"].show_next_date)
        self.assertNotIn("next_date", hidden.context["form"].fields)
        self.assertNotIn(
            "Next date (optional)",
            hidden.content.decode(),
        )

        normal = Completion.objects.create(
            task=self.task,
            completed_on=self.today,
        )
        normal_edit_url = reverse("completion_edit", args=[self.task.pk, normal.pk])
        hidden_normal = self.client.get(normal_edit_url)
        self.assertNotIn("next_date", hidden_normal.context["form"].fields)
        injected = self.client.post(
            normal_edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": "",
                "next_date": (self.today + timedelta(days=4)).isoformat(),
                "note": "",
            },
            follow=True,
        )
        self.assertContains(injected, "No changes to save.")
        normal.refresh_from_db()
        self.assertIsNone(normal.next_date)


class CompletionRevisionNextDateTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.next_task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )

    def test_next_date_only_edits_create_revisions_render_transitions_and_noop(self):
        completion = Completion.objects.create(
            task=self.next_task,
            completed_on=self.today,
            attributed_to=self.user,
            next_date=self.today + timedelta(days=5),
        )
        self.assertEqual(completion.next_date, self.today + timedelta(days=5))
        edit_url = reverse(
            "completion_edit", args=[self.next_task.pk, completion.pk]
        )
        detail_url = reverse("task_detail", args=[self.next_task.pk])

        initial_detail = self.client.get(detail_url)
        self.assertContains(
            initial_detail,
            f'Recorded next date: <time datetime="{(self.today + timedelta(days=5)).isoformat()}">',
            html=False,
        )

        noop = self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": (self.today + timedelta(days=5)).isoformat(),
                "note": "",
            },
            follow=True,
        )
        self.assertContains(noop, "No changes to save.")
        self.assertFalse(CompletionRevision.objects.exists())

        changed = self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": (self.today + timedelta(days=10)).isoformat(),
                "note": "",
            },
            follow=True,
        )
        self.assertContains(changed, "Completion corrected.")
        self.assertContains(changed, "Edited")
        revision = CompletionRevision.objects.get(completion=completion)
        self.assertEqual(revision.previous_next_date, self.today + timedelta(days=5))
        self.assertEqual(revision.new_next_date, self.today + timedelta(days=10))
        self.assertTrue(revision.next_date_changed)
        self.assertFalse(revision.note_changed)
        html = changed.content.decode()
        self.assertIn('class="revision-next-date-change"', html)
        self.assertIn('<span class="revision-next-date-label">Next date:</span>', html)
        self.assertIn((self.today + timedelta(days=5)).strftime("%b %-d, %Y"), html)
        self.assertIn((self.today + timedelta(days=10)).strftime("%b %-d, %Y"), html)
        self.assertIn(
            '<span aria-hidden="true">&rarr;</span><span class="visually-hidden"> changed to </span>',
            html,
        )
        self.assertNotIn('class="revision-note-change"', html)

        cleared = self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": "",
                "note": "",
            },
            follow=True,
        )
        self.assertContains(cleared, "No next date set")
        clear_html = cleared.content.decode()
        self.assertIn('<span class="revision-next-date-empty">Not set</span>', clear_html)
        self.assertIn("Correction history (2)", clear_html)
        completion.refresh_from_db()
        self.assertIsNone(completion.next_date)
        latest_revision = completion.revisions.first()
        self.assertEqual(latest_revision.previous_next_date, self.today + timedelta(days=10))
        self.assertIsNone(latest_revision.new_next_date)
        self.assertTrue(latest_revision.next_date_changed)

        restored = self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": (self.today + timedelta(days=2)).isoformat(),
                "note": "",
            },
            follow=True,
        )
        self.assertContains(restored, "Correction history (3)")
        final_revision = completion.revisions.first()
        self.assertIsNone(final_revision.previous_next_date)
        self.assertEqual(final_revision.new_next_date, self.today + timedelta(days=2))

    def test_next_date_and_note_edit_revision_and_undo_restores_all_fields(self):
        completion = Completion.objects.create(
            task=self.next_task,
            completed_on=self.today - timedelta(days=2),
            attributed_to=self.user,
            note="Old note",
            next_date=self.today + timedelta(days=5),
        )
        edit_url = reverse(
            "completion_edit", args=[self.next_task.pk, completion.pk]
        )
        response = self.client.post(
            edit_url,
            {
                "completed_on": (self.today - timedelta(days=1)).isoformat(),
                "attributed_to": "",
                "next_date": (self.today + timedelta(days=9)).isoformat(),
                "note": "New note",
            },
            follow=True,
        )
        self.assertContains(response, "Completion corrected.")
        html = response.content.decode()
        self.assertIn('class="revision-next-date-change"', html)
        self.assertIn('class="revision-note-change"', html)
        self.assertIn("New note", html)
        self.assertIn("Recorded next date:", html)
        revision = CompletionRevision.objects.get(completion=completion)
        self.assertEqual(revision.previous_completed_on, self.today - timedelta(days=2))
        self.assertEqual(revision.new_completed_on, self.today - timedelta(days=1))
        self.assertEqual(revision.previous_attributed_to, self.user)
        self.assertIsNone(revision.new_attributed_to)
        self.assertEqual(revision.previous_note, "Old note")
        self.assertEqual(revision.new_note, "New note")
        self.assertEqual(revision.previous_next_date, self.today + timedelta(days=5))
        self.assertEqual(revision.new_next_date, self.today + timedelta(days=9))

        undo = self.client.post(
            reverse(
                "completion_undo",
                args=[self.next_task.pk, completion.pk, revision.pk],
            ),
            follow=True,
        )
        self.assertContains(undo, "Correction undone.")
        completion.refresh_from_db()
        revision.refresh_from_db()
        self.assertEqual(completion.completed_on, self.today - timedelta(days=2))
        self.assertEqual(completion.attributed_to, self.user)
        self.assertEqual(completion.note, "Old note")
        self.assertEqual(completion.next_date, self.today + timedelta(days=5))
        self.assertIsNotNone(revision.undone_at)
        self.assertContains(undo, "Recorded next date:")

    def test_legacy_null_next_date_revision_renders_no_line_and_undo_restores_none(self):
        completion = Completion.objects.create(
            task=self.next_task,
            completed_on=self.today,
            attributed_to=self.user,
            next_date=self.today + timedelta(days=4),
        )
        legacy = CompletionRevision.objects.create(
            completion=completion,
            previous_completed_on=self.today - timedelta(days=1),
            previous_attributed_to=None,
            previous_note="",
            new_completed_on=self.today,
            new_attributed_to=self.user,
            new_note="",
            changed_by=self.user,
        )
        detail = self.client.get(reverse("task_detail", args=[self.next_task.pk]))
        self.assertNotIn(
            'class="revision-next-date-change"',
            detail.content.decode(),
        )
        undo = self.client.post(
            reverse(
                "completion_undo",
                args=[self.next_task.pk, completion.pk, legacy.pk],
            ),
            follow=True,
        )
        self.assertContains(undo, "Correction undone.")
        completion.refresh_from_db()
        self.assertEqual(completion.completed_on, self.today - timedelta(days=1))
        self.assertIsNone(completion.next_date)
        self.assertIsNone(completion.attributed_to_id)
        self.assertEqual(completion.note, "")


class ScheduleAndDetailNextDateTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.task.delete()

    def test_schedule_next_date_card_copy_and_call_to_action(self):
        interval_task = Task.objects.create(
            household=self.household,
            name="Maki bath",
            target_interval_days=7,
        )
        next_task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        response = self.client.get(reverse("schedule"))
        html = response.content.decode()
        self.assertNotContains(
            response,
            "See how long it has been since each care task was last done.",
        )
        self.assertIn(
            f'<p class="context-title"><time datetime="{self.today.isoformat()}">',
            html,
        )
        self.assertIn('<p class="context-summary">2 tasks up next</p>', html)
        self.assertNotIn("Suggested dates are estimates, not deadlines.", html)

        def card_for(task):
            return html.split(f'id="task-title-{task.pk}"', 1)[1].split(
                "</article>", 1
            )[0]

        next_card = card_for(next_task)
        self.assertIn("Next date set each time", next_card)
        self.assertNotIn("Next-date schedule", next_card)
        self.assertIn("No next date set", next_card)
        self.assertIn("date-chip is-unset task-next-date", next_card)
        self.assertNotIn("Suggested", next_card)
        self.assertNotIn("Target", next_card)
        self.assertIn("Log completion", next_card)
        self.assertIn(
            f'href="{reverse("completion_create", args=[next_task.pk])}?next=/"',
            next_card,
        )
        self.assertNotIn("quick-log-form", next_card)
        self.assertNotIn("Log done today", next_card)
        self.assertIn("View history", next_card)
        self.assertIn('aria-label="Log completion for Maki vet"', next_card)
        self.assertIn('aria-label="View history for Maki vet"', next_card)

        interval_card = card_for(interval_task)
        self.assertIn("Log done today", interval_card)
        self.assertIn("quick-log-form", interval_card)
        self.assertIn("Target: Every 7 days", interval_card)
        self.assertNotIn("Target every", interval_card)

        next_date = self.today + timedelta(days=4)
        Completion.objects.create(
            task=next_task,
            completed_on=self.today - timedelta(days=2),
            next_date=next_date,
        )
        dated = self.client.get(reverse("schedule"))
        dated_html = dated.content.decode()
        dated_card = dated_html.split(
            f'id="task-title-{next_task.pk}"', 1
        )[1].split("</article>", 1)[0]
        self.assertIn("date-chip is-scheduled task-next-date", dated_card)
        self.assertIn(
            f'Next date: <time datetime="{next_date.isoformat()}">{next_date.strftime("%b %-d, %Y")}</time>',
            dated_card,
        )
        self.assertNotIn("No next date set", dated_card)
        self.assertNotIn("Suggested", dated_card)
        self.assertNotIn("Log done today", dated_card)
        self.assertIn("Log completion", dated_card)

    def test_schedule_sorts_uncompleted_then_dated_then_undated_and_completed_today_actions(self):
        Task.objects.create(household=self.household, name="Zeta never")
        overdue = Task.objects.create(
            household=self.household,
            name="Bravo overdue",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        Completion.objects.create(
            task=overdue,
            completed_on=self.today - timedelta(days=5),
            next_date=self.today - timedelta(days=2),
        )
        suggested = Task.objects.create(
            household=self.household,
            name="Charlie suggested",
            target_interval_days=3,
        )
        Completion.objects.create(
            task=suggested,
            completed_on=self.today - timedelta(days=1),
        )
        scheduled_later = Task.objects.create(
            household=self.household,
            name="Alpha scheduled",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        Completion.objects.create(
            task=scheduled_later,
            completed_on=self.today,
            next_date=self.today + timedelta(days=4),
        )
        undated_sched = Task.objects.create(
            household=self.household,
            name="Delta undated",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        Completion.objects.create(
            task=undated_sched,
            completed_on=self.today,
        )
        undated_interval = Task.objects.create(
            household=self.household,
            name="Echo undated",
        )
        Completion.objects.create(
            task=undated_interval,
            completed_on=self.today,
        )
        response = self.client.get(reverse("schedule"))
        done_today = response.context["done_today_tasks"]
        remaining = response.context["remaining_tasks"]
        self.assertEqual(
            [task.name for task in done_today],
            ["Echo undated", "Delta undated", "Alpha scheduled"],
        )
        self.assertEqual(
            [task.name for task in remaining],
            ["Zeta never", "Bravo overdue", "Charlie suggested"],
        )
        self.assertEqual(
            [task.name for task in response.context["tasks"]],
            [task.name for task in done_today]
            + [task.name for task in remaining],
        )
        html = response.content.decode()

        def card_for(task):
            return html.split(f'id="task-title-{task.pk}"', 1)[1].split(
                "</article>", 1
            )[0]

        overdue_card = card_for(overdue)
        self.assertIn("Log completion", overdue_card)
        self.assertNotIn("quick-log-form", overdue_card)
        suggested_card = card_for(suggested)
        self.assertIn("quick-log-form", suggested_card)
        self.assertIn("Log done today", suggested_card)
        self.assertIn("Suggested:", suggested_card)
        self.assertIn("date-chip is-suggested task-suggestion", suggested_card)
        for completed_today_task in (scheduled_later, undated_sched, undated_interval):
            with self.subTest(task=completed_today_task.name):
                card = card_for(completed_today_task)
                self.assertIn("Done today", card)
                self.assertIn("Log another date", card)
                self.assertIn("View history", card)
                self.assertNotIn("button-primary", card.split("task-actions", 1)[1])
        self.assertIn("No next date set", card_for(undated_sched))

    def test_detail_next_date_summary_set_update_links_recorded_next_date_and_archive_restore(self):
        next_task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        detail_url = reverse("task_detail", args=[next_task.pk])
        initial = self.client.get(detail_url)
        initial_html = initial.content.decode()
        self.assertIn("Next date set after each completion", initial_html)
        self.assertIn("No next date set", initial_html)
        self.assertNotIn("Suggested next date:", initial_html)
        self.assertNotIn("Set next date", initial_html)

        next_date = self.today
        completion = Completion.objects.create(
            task=next_task,
            completed_on=self.today,
            attributed_to=self.user,
            next_date=next_date,
        )
        calendar_next = "/calendar/?month=2026-01"
        detail = self.client.get(detail_url, {"next": calendar_next})
        detail_html = detail.content.decode()
        self.assertIn(
            f'<span class="visually-hidden">Next date: </span><time datetime="{next_date.isoformat()}">{next_date.strftime("%b %-d, %Y")}</time>',
            detail_html,
        )
        self.assertIn(
            f'href="{reverse("completion_edit", args=[next_task.pk, completion.pk])}?next={quote(calendar_next, safe="/")}"',
            detail_html,
        )
        self.assertIn("Update next date", detail_html)
        self.assertIn("Recorded next date:", detail_html)
        self.assertIn(
            f'<time datetime="{next_date.isoformat()}">{next_date.strftime("%b %-d, %Y")}</time>',
            detail_html,
        )

        blank_task = Task.objects.create(
            household=self.household,
            name="Maki groom",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        blank_completion = Completion.objects.create(
            task=blank_task,
            completed_on=self.today,
            attributed_to=self.user,
        )
        blank_detail = self.client.get(reverse("task_detail", args=[blank_task.pk]))
        self.assertContains(blank_detail, "No next date set")
        self.assertContains(blank_detail, "Set next date")
        self.assertContains(
            blank_detail,
            f'href="{reverse("completion_edit", args=[blank_task.pk, blank_completion.pk])}"',
        )

        self.client.post(reverse("task_archive", args=[next_task.pk]))
        archived_detail = self.client.get(detail_url)
        archived_html = archived_detail.content.decode()
        self.assertNotIn("Next date:", archived_html)
        self.assertNotIn("No next date set", archived_html)
        self.assertNotIn("Update next date", archived_html)
        self.assertNotIn("Set next date", archived_html)
        self.assertNotIn("Suggested next date:", archived_html)
        self.assertIn("Recorded next date:", archived_html)
        self.assertNotIn("Log completion", archived_html)

        self.client.post(reverse("task_archive", args=[blank_task.pk]))
        current_month = self.today.replace(day=1).strftime("%Y-%m")
        archived_calendar = self.client.get(
            reverse("calendar"),
            {"month": current_month},
        )
        archived_html = archived_calendar.content.decode()
        self.assertNotIn("calendar-entry is-scheduled", archived_html)
        self.assertIn("calendar-entry is-completed is-archived", archived_html)
        archived_upcoming = archived_calendar.context["next_dates"]
        self.assertEqual(archived_upcoming, [])

        self.client.post(reverse("task_restore", args=[next_task.pk]))
        restored_detail = self.client.get(detail_url)
        restored_html = restored_detail.content.decode()
        self.assertIn("Next date:", restored_html)
        self.assertIn("Update next date", restored_html)
        self.assertIn("Recorded next date:", restored_html)

        restored_calendar = self.client.get(
            reverse("calendar"),
            {"month": current_month},
        )
        restored_calendar_html = restored_calendar.content.decode()
        self.assertIn("calendar-entry is-scheduled", restored_calendar_html)
        scheduled_entry = next(
            entry
            for day in restored_calendar.context["days"]
            for entry in day["entries"]
            if entry["kind"] == "scheduled"
            and entry["task"].pk == next_task.pk
        )
        self.assertEqual(scheduled_entry["kind_label"], "Scheduled")
        self.assertEqual(
            restored_calendar.context["undated_empty_note"],
            "Every active task has a scheduled or suggested date.",
        )


class CalendarScheduledDatesTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.task.delete()

    def create_next_task(
        self,
        name,
        *,
        completed_on=None,
        next_date=None,
        category=None,
        archived=False,
        note="",
    ):
        task = Task.objects.create(
            household=self.household,
            name=name,
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
            category=category,
        )
        Completion.objects.create(
            task=task,
            completed_on=completed_on or self.today,
            next_date=next_date,
            note=note,
        )
        if archived:
            task.archived_at = timezone.now()
            task.save(update_fields=("archived_at",))
        return task

    def test_scheduled_entry_encoding_accessible_name_legend_and_note_absence(self):
        task = self.create_next_task(
            "Maki vet",
            next_date=self.today,
            note="Secret completion note",
        )
        response = self.client.get(reverse("calendar"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("calendar-legend-chip is-scheduled", html)
        self.assertIn("calendar-legend-chip is-scheduled\"><span class=\"calendar-entry-icon\" aria-hidden=\"true\"><svg class=\"icon icon-calendar\"", html)
        self.assertIn("Scheduled</span>", html)
        scheduled_context = next(
            entry
            for day in response.context["days"]
            for entry in day["entries"]
            if entry["kind"] == "scheduled" and entry["task"].pk == task.pk
        )
        self.assertEqual(scheduled_context["kind_label"], "Scheduled")
        self.assertEqual(scheduled_context["meta"], "")
        self.assertFalse(scheduled_context.get("has_note"))
        entry_match = re.search(
            r'(?s)<li class="calendar-entry is-scheduled">.*?</li>',
            html,
        )
        self.assertIsNotNone(entry_match)
        entry_html = entry_match.group(0)
        self.assertIn(
            '<span class="visually-hidden">Scheduled next date: </span>',
            entry_html,
        )
        self.assertIn("icon-calendar", entry_html)
        self.assertNotIn("calendar-entry-note", entry_html)
        self.assertNotIn("Has note", entry_html)
        self.assertNotIn("Secret completion note", html)
        self.assertIn("calendar-entry is-completed", html)
        self.assertIn("calendar-entry-note", html)

    def test_scheduled_legend_is_visible_without_scheduled_tasks_and_date_max_is_safe(self):
        interval = Task.objects.create(
            household=self.household,
            name="Maki bath",
            target_interval_days=7,
        )
        Completion.objects.create(task=interval, completed_on=self.today)
        plain = self.client.get(reverse("calendar"))
        plain_html = plain.content.decode()
        self.assertIn("calendar-legend-chip is-scheduled", plain_html)
        self.assertIn("icon-calendar", plain_html)
        self.assertIn("Scheduled", plain_html)

        max_task = self.create_next_task("Forever care", next_date=date.max)
        schedule = self.client.get(reverse("schedule"))
        self.assertContains(schedule, "Forever care")
        self.assertContains(schedule, "Dec 31, 9999")
        calendar_response = self.client.get(
            reverse("calendar"),
            {"month": "9999-12"},
        )
        self.assertEqual(calendar_response.status_code, 200)
        self.assertIsNone(calendar_response.context["next_month_url"])
        self.assertEqual(
            calendar_response.context["previous_month_url"],
            "?month=9999-11",
        )
        self.assertTrue(
            any(
                entry["kind"] == "scheduled"
                and entry["task"].pk == max_task.pk
                for day in calendar_response.context["days"]
                for entry in day["entries"]
            )
        )

    def test_archived_next_date_task_has_completed_entry_only_and_restore_resurfaces(self):
        task = self.create_next_task("Maki vet", next_date=self.today)
        self.client.post(reverse("task_archive", args=[task.pk]))
        response = self.client.get(reverse("calendar"))
        html = response.content.decode()
        self.assertNotIn("calendar-entry is-scheduled", html)
        self.assertIn("calendar-entry is-completed is-archived", html)
        entries = [
            entry
            for day in response.context["days"]
            for entry in day["entries"]
        ]
        self.assertTrue(
            any(
                entry["kind"] == "completed"
                and entry["task"].pk == task.pk
                and entry["archived"]
                for entry in entries
            )
        )
        self.assertFalse(any(entry["kind"] == "scheduled" for entry in entries))
        self.assertEqual(response.context["next_dates"], [])
        self.assertNotIn(
            task.pk,
            [undated.pk for undated in response.context["undated_tasks"]],
        )

        self.client.post(reverse("task_restore", args=[task.pk]))
        restored = self.client.get(reverse("calendar"))
        restored_html = restored.content.decode()
        self.assertIn("calendar-entry is-scheduled", restored_html)
        self.assertEqual(
            len(restored.context["next_dates"]),
            1,
        )
        self.assertEqual(
            restored.context["next_dates"][0]["entries"][0]["kind"],
            "scheduled",
        )

    def test_calendar_filters_cover_scheduled_entries_upcoming_undated_and_jump(self):
        root = TaskCategory.resolve(self.household, "Dogs", None)
        vet = TaskCategory.resolve(self.household, "Dogs", "Veterinary")
        cats = TaskCategory.resolve(self.household, "Cats", None)
        next_month_first = (self.today.replace(day=28) + timedelta(days=4)).replace(
            day=1
        )
        if next_month_first <= self.today:
            next_month_first = (
                next_month_first.replace(day=28) + timedelta(days=4)
            ).replace(day=1)
        maki_vet = self.create_next_task(
            "Maki vet",
            next_date=next_month_first,
            category=vet,
        )
        cat_meds = self.create_next_task(
            "Cat meds",
            next_date=self.today + timedelta(days=1),
            category=cats,
        )
        blank_plan = self.create_next_task("Blank plan", next_date=None)
        plant = Task.objects.create(
            household=self.household,
            name="Plant care",
            target_interval_days=3,
        )
        Completion.objects.create(task=plant, completed_on=self.today)
        self.create_next_task(
            "Old vet",
            next_date=next_month_first,
            category=vet,
            archived=True,
        )

        current = self.client.get(reverse("calendar"))
        next_entries = [
            entry
            for next_date in current.context["next_dates"]
            for entry in next_date["entries"]
        ]
        self.assertEqual(
            {entry["task"].pk for entry in next_entries},
            {maki_vet.pk, cat_meds.pk, plant.pk},
        )
        kinds = {entry["task"].pk: (entry["kind"], entry["kind_label"]) for entry in next_entries}
        self.assertEqual(kinds[maki_vet.pk], ("scheduled", "Scheduled"))
        self.assertEqual(kinds[cat_meds.pk], ("scheduled", "Scheduled"))
        self.assertEqual(kinds[plant.pk], ("suggested", "Suggested"))
        self.assertEqual(
            [task.pk for task in current.context["undated_tasks"]],
            [blank_plan.pk],
        )
        current_html = current.content.decode()
        self.assertIn('class="tag tag-scheduled">Scheduled</span>', current_html)
        self.assertIn('class="tag tag-suggested">Suggested</span>', current_html)
        self.assertNotIn("Old vet", current_html.split('class="next-dates"', 1)[1].split("</section>", 1)[0])

        filtered_category = self.client.get(
            reverse("calendar"),
            {"category": root.pk},
        )
        self.assertEqual(
            [
                entry["task"].pk
                for next_date in filtered_category.context["next_dates"]
                for entry in next_date["entries"]
            ],
            [maki_vet.pk],
        )
        self.assertEqual(filtered_category.context["undated_tasks"], [])
        self.assertEqual(
            filtered_category.context["undated_empty_note"],
            "No undated tasks match this filter.",
        )
        self.assertContains(filtered_category, "Clear filter")
        self.assertContains(filtered_category, "Showing Dogs")

        filtered_subcategory = self.client.get(
            reverse("calendar"),
            {"category": root.pk, "subcategory": vet.pk},
        )
        self.assertEqual(
            [
                entry["task"].pk
                for next_date in filtered_subcategory.context["next_dates"]
                for entry in next_date["entries"]
            ],
            [maki_vet.pk],
        )
        self.assertContains(filtered_subcategory, "Showing Dogs / Veterinary")

        filtered_task = self.client.get(
            reverse("calendar"),
            {"task": blank_plan.pk},
        )
        self.assertEqual(
            [task.pk for task in filtered_task.context["undated_tasks"]],
            [blank_plan.pk],
        )
        self.assertEqual(filtered_task.context["next_dates"], [])
        filtered_entries = [
            entry
            for day in filtered_task.context["days"]
            for entry in day["entries"]
        ]
        self.assertTrue(filtered_entries)
        self.assertTrue(
            all(
                entry["kind"] == "completed"
                and entry["task"].pk == blank_plan.pk
                for entry in filtered_entries
            )
        )

        target_month = next_month_first.replace(day=1)
        target_response = self.client.get(
            reverse("calendar"),
            {
                "month": target_month.strftime("%Y-%m"),
                "category": root.pk,
            },
        )
        scheduled_entries = [
            entry
            for day in target_response.context["days"]
            for entry in day["entries"]
        ]
        self.assertEqual(len(scheduled_entries), 1)
        self.assertEqual(scheduled_entries[0]["kind"], "scheduled")
        self.assertEqual(scheduled_entries[0]["task"].pk, maki_vet.pk)
        self.assertContains(
            target_response,
            '<span class="visually-hidden">Scheduled next date: </span>',
        )

        previous_month = (self.today.replace(day=1) - timedelta(days=1)).replace(
            day=1
        )
        empty = self.client.get(
            reverse("calendar"),
            {"month": previous_month.strftime("%Y-%m"), "category": root.pk},
        )
        self.assertEqual(empty.context["jump_month"], target_month)
        self.assertEqual(
            empty.context["jump_url"],
            f"?month={target_month.strftime('%Y-%m')}&category={root.pk}",
        )
        self.assertContains(
            empty,
            f"No completions, scheduled dates, or suggested dates in {previous_month.strftime('%B %Y')}.",
        )
        self.assertContains(
            empty,
            f"Jump to {target_month.strftime('%B %Y')}",
        )

    def test_scheduled_and_suggested_same_day_ordering_and_upcoming_year_boundary(self):
        scheduled = self.create_next_task("Zeta scheduled", next_date=self.today)
        suggested_task = Task.objects.create(
            household=self.household,
            name="Alpha suggested",
            target_interval_days=1,
        )
        Completion.objects.create(
            task=suggested_task,
            completed_on=self.today - timedelta(days=1),
        )
        past = self.create_next_task(
            "Past plan",
            completed_on=self.today - timedelta(days=10),
            next_date=self.today - timedelta(days=2),
        )
        next_year = date(self.today.year + 1, 1, 15)
        future_year = self.create_next_task("Next year plan", next_date=next_year)

        response = self.client.get(reverse("calendar"))
        upcoming = response.context["next_dates"]
        today_entries = next(
            next_date["entries"]
            for next_date in upcoming
            if next_date["date"] == self.today
        )
        self.assertEqual(
            [entry["task"].pk for entry in today_entries],
            [scheduled.pk, suggested_task.pk],
        )
        self.assertEqual(
            [entry["kind"] for entry in today_entries],
            ["scheduled", "suggested"],
        )
        first_day_entries = next(
            day["entries"]
            for day in response.context["days"]
            if day["date"] == self.today
        )
        kind_order = {"completed": 0, "scheduled": 1, "suggested": 2}
        first_day_kinds = [entry["kind"] for entry in first_day_entries]
        self.assertEqual(
            first_day_kinds,
            sorted(first_day_kinds, key=kind_order.__getitem__),
        )
        self.assertIn("completed", first_day_kinds)
        self.assertIn("scheduled", first_day_kinds)
        self.assertIn("suggested", first_day_kinds)
        all_upcoming_pks = {
            entry["task"].pk
            for next_date in upcoming
            for entry in next_date["entries"]
        }
        self.assertNotIn(past.pk, all_upcoming_pks)
        self.assertIn(scheduled.pk, all_upcoming_pks)
        self.assertIn(future_year.pk, all_upcoming_pks)
        html = response.content.decode()
        self.assertIn(
            f'<time datetime="{next_year.isoformat()}">{format_date(next_year, "D, M j, Y")}</time>',
            html,
        )
        self.assertIn(
            f'<time datetime="{self.today.isoformat()}">{format_date(self.today, "D, M j")}</time>',
            html,
        )
        self.assertContains(response, "Estimates from last completion and target rhythm, plus recorded next dates.")
        self.assertContains(response, 'aria-label="Completed, scheduled, and suggested dates for')

    def test_jump_offers_month_for_fourth_upcoming_scheduled_date(self):
        for name, offset in (
            ("One", 1),
            ("Two", 35),
            ("Three", 70),
            ("Four", 140),
        ):
            self.create_next_task(name, next_date=self.today + timedelta(days=offset))

        fourth_date = self.today + timedelta(days=140)
        target_month = fourth_date.replace(day=1)
        selected_month = (target_month - timedelta(days=1)).replace(day=1)
        response = self.client.get(
            reverse("calendar"),
            {"month": selected_month.strftime("%Y-%m")},
        )
        self.assertEqual(len(response.context["next_dates"]), 3)
        self.assertFalse(response.context["days"])
        self.assertEqual(response.context["jump_month"], target_month)
        self.assertEqual(
            response.context["jump_url"],
            f"?month={target_month.strftime('%Y-%m')}",
        )
        self.assertContains(response, f"Jump to {target_month.strftime('%B %Y')}")


class NextDateAuthorizationAndSafeNextTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.next_task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        self.next_completion = Completion.objects.create(
            task=self.next_task,
            completed_on=self.today,
            attributed_to=self.user,
            next_date=self.today + timedelta(days=3),
        )
        self.other_user = User.objects.create_user(
            username="other-next-date-member",
            password="Other-pass-42!",
        )
        self.other_household = Household.objects.create()
        Membership.objects.create(
            user=self.other_user,
            household=self.other_household,
        )
        self.other_task = Task.objects.create(
            household=self.other_household,
            name="Foreign vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        self.other_completion = Completion.objects.create(
            task=self.other_task,
            completed_on=self.today,
            next_date=self.today + timedelta(days=4),
        )
        self.other_revision = CompletionRevision.objects.create(
            completion=self.other_completion,
            previous_completed_on=self.today - timedelta(days=1),
            new_completed_on=self.today,
            previous_next_date=self.today + timedelta(days=2),
            new_next_date=self.today + timedelta(days=4),
            changed_by=self.other_user,
        )

    def test_foreign_next_date_task_and_completion_ids_return_404_without_mutation(self):
        self.client.force_login(self.user)
        for url in (
            reverse("task_detail", args=[self.other_task.pk]),
            reverse("task_edit", args=[self.other_task.pk]),
            reverse("completion_create", args=[self.other_task.pk]),
            reverse(
                "completion_edit",
                args=[self.other_task.pk, self.other_completion.pk],
            ),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

        task_edit = self.client.post(
            reverse("task_edit", args=[self.other_task.pk]),
            {
                "name": "Hijacked next date task",
                "scheduling_mode": Task.SchedulingMode.INTERVAL,
                "target_interval_days": "5",
            },
        )
        self.assertEqual(task_edit.status_code, 404)
        self.other_task.refresh_from_db()
        self.assertEqual(self.other_task.name, "Foreign vet")
        self.assertEqual(
            self.other_task.scheduling_mode,
            Task.SchedulingMode.NEXT_DATE,
        )
        self.assertIsNone(self.other_task.target_interval_days)

        archive = self.client.post(
            reverse("task_archive", args=[self.other_task.pk])
        )
        self.assertEqual(archive.status_code, 404)
        self.other_task.refresh_from_db()
        self.assertIsNone(self.other_task.archived_at)

        create = self.client.post(
            reverse("completion_create", args=[self.other_task.pk]),
            {
                "completed_on": (self.today - timedelta(days=1)).isoformat(),
                "attributed_to": "",
                "next_date": (self.today + timedelta(days=9)).isoformat(),
            },
        )
        self.assertEqual(create.status_code, 404)
        self.assertEqual(self.other_task.completions.count(), 1)

        edit = self.client.post(
            reverse(
                "completion_edit",
                args=[self.other_task.pk, self.other_completion.pk],
            ),
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": "",
                "next_date": (self.today + timedelta(days=20)).isoformat(),
            },
        )
        self.assertEqual(edit.status_code, 404)
        self.other_completion.refresh_from_db()
        self.assertEqual(
            self.other_completion.next_date,
            self.today + timedelta(days=4),
        )

        undo = self.client.post(
            reverse(
                "completion_undo",
                args=[self.other_task.pk, self.other_completion.pk, self.other_revision.pk],
            )
        )
        self.assertEqual(undo.status_code, 404)
        self.other_revision.refresh_from_db()
        self.assertIsNone(self.other_revision.undone_at)

        schedule = self.client.get(reverse("schedule"))
        self.assertNotContains(schedule, "Foreign vet")
        calendar_response = self.client.get(reverse("calendar"))
        self.assertNotContains(calendar_response, "Foreign vet")

    def test_next_date_routes_require_login_and_reject_memberless_users(self):
        self.client.logout()
        detail_url = reverse("task_detail", args=[self.next_task.pk])
        for url in (
            reverse("schedule"),
            reverse("calendar"),
            detail_url,
            reverse("completion_create", args=[self.next_task.pk]),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("login"), response["Location"])
        unauth_post = self.client.post(
            reverse("task_archive", args=[self.next_task.pk])
        )
        self.assertEqual(unauth_post.status_code, 302)
        self.next_task.refresh_from_db()
        self.assertIsNone(self.next_task.archived_at)

        memberless = User.objects.create_user(
            username="memberless-next-date",
            password="Memberless-pass-42!",
        )
        self.client.force_login(memberless)
        self.assertEqual(self.client.get(detail_url).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse("completion_create", args=[self.next_task.pk]),
                {
                    "completed_on": self.today.isoformat(),
                    "next_date": (self.today + timedelta(days=1)).isoformat(),
                },
            ).status_code,
            403,
        )

    def test_next_date_safe_next_links_and_redirects(self):
        self.client.force_login(self.user)
        next_path = "/calendar/?month=2026-01"
        detail_url = reverse("task_detail", args=[self.next_task.pk])
        detail = self.client.get(detail_url, {"next": next_path})
        detail_html = detail.content.decode()
        self.assertIn(
            f'href="{reverse("completion_edit", args=[self.next_task.pk, self.next_completion.pk])}?next={quote(next_path, safe="/")}"',
            detail_html,
        )

        edit_url = reverse(
            "completion_edit",
            args=[self.next_task.pk, self.next_completion.pk],
        )
        edit = self.client.get(edit_url, {"next": next_path})
        edit_html = edit.content.decode()
        self.assertIn(f'<input type="hidden" name="next" value="{next_path}">', edit_html)
        self.assertIn(f'href="{next_path}"', edit_html)

        changed = self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": (self.today + timedelta(days=8)).isoformat(),
                "note": "",
                "next": next_path,
            },
        )
        self.assertEqual(changed.status_code, 302)
        self.assertEqual(changed["Location"], next_path)
        self.next_completion.refresh_from_db()
        self.assertEqual(
            self.next_completion.next_date,
            self.today + timedelta(days=8),
        )
        detail_with_next = self.client.get(detail_url, {"next": next_path})
        self.assertIn(
            f'name="next" value="{next_path}"',
            detail_with_next.content.decode(),
        )
        self.assertIn("Undo correction", detail_with_next.content.decode())

        malicious_next = "https://evil.example/phish"
        malicious_detail = self.client.get(detail_url, {"next": malicious_next})
        malicious_html = malicious_detail.content.decode()
        self.assertNotIn("evil.example", malicious_html)
        self.assertIn(
            f'href="{reverse("completion_edit", args=[self.next_task.pk, self.next_completion.pk])}"',
            malicious_html,
        )

        malicious_edit = self.client.post(
            edit_url,
            {
                "completed_on": self.today.isoformat(),
                "attributed_to": str(self.user.pk),
                "next_date": (self.today + timedelta(days=6)).isoformat(),
                "note": "",
                "next": malicious_next,
            },
        )
        self.assertEqual(malicious_edit.status_code, 302)
        self.assertEqual(
            malicious_edit["Location"],
            detail_url,
        )

        create_url = reverse("completion_create", args=[self.next_task.pk])
        malicious_create = self.client.post(
            create_url,
            {
                "completed_on": (self.today - timedelta(days=1)).isoformat(),
                "attributed_to": "",
                "next_date": (self.today + timedelta(days=7)).isoformat(),
                "note": "",
                "next": malicious_next,
            },
        )
        self.assertEqual(malicious_create.status_code, 302)
        self.assertEqual(malicious_create["Location"], detail_url)


class StaleInstanceCrossFieldValidationTests(Slice2BaseTestCase):
    def setUp(self):
        super().setUp()
        self.next_task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )

    def test_duplicate_completed_on_with_valid_next_date_has_no_stale_next_date_error(self):
        duplicate_date = self.today - timedelta(days=5)
        completion = Completion.objects.create(
            task=self.next_task,
            completed_on=self.today,
            next_date=self.today + timedelta(days=10),
        )
        Completion.objects.create(
            task=self.next_task,
            completed_on=duplicate_date,
        )
        response = self.client.post(
            reverse(
                "completion_edit",
                args=[self.next_task.pk, completion.pk],
            ),
            {
                "completed_on": duplicate_date.isoformat(),
                "attributed_to": "",
                "next_date": duplicate_date.isoformat(),
                "note": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(
            form.errors["completed_on"],
            ["A completion already exists on this date."],
        )
        self.assertNotIn("next_date", form.errors)
        completion.refresh_from_db()
        self.assertEqual(completion.completed_on, self.today)
        self.assertEqual(
            completion.next_date,
            self.today + timedelta(days=10),
        )

    def test_future_completed_on_with_valid_next_date_has_no_stale_next_date_error(self):
        completion = Completion.objects.create(
            task=self.next_task,
            completed_on=self.today - timedelta(days=1),
            next_date=self.today + timedelta(days=5),
        )
        response = self.client.post(
            reverse(
                "completion_edit",
                args=[self.next_task.pk, completion.pk],
            ),
            {
                "completed_on": (self.today + timedelta(days=1)).isoformat(),
                "attributed_to": "",
                "next_date": (self.today - timedelta(days=2)).isoformat(),
                "note": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(
            form.errors["completed_on"],
            ["Completion date cannot be in the future."],
        )
        self.assertNotIn("next_date", form.errors)
        completion.refresh_from_db()
        self.assertEqual(completion.completed_on, self.today - timedelta(days=1))
        self.assertEqual(completion.next_date, self.today + timedelta(days=5))

    def test_malformed_next_date_with_new_completed_on_has_single_field_error(self):
        completion = Completion.objects.create(
            task=self.next_task,
            completed_on=self.today - timedelta(days=10),
            next_date=self.today - timedelta(days=5),
        )
        response = self.client.post(
            reverse(
                "completion_edit",
                args=[self.next_task.pk, completion.pk],
            ),
            {
                "completed_on": (self.today - timedelta(days=2)).isoformat(),
                "attributed_to": "",
                "next_date": "not-a-date",
                "note": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        next_errors = form.errors["next_date"]
        self.assertEqual(len(next_errors), 1)
        self.assertIn("valid date", next_errors[0].lower())
        self.assertNotIn("Next date cannot be before", next_errors[0])
        self.assertNotIn("completed_on", form.errors)
        completion.refresh_from_db()
        self.assertEqual(completion.completed_on, self.today - timedelta(days=10))
        self.assertEqual(completion.next_date, self.today - timedelta(days=5))

    def test_next_date_task_invalid_mode_with_interval_has_no_stale_interval_error(self):
        response = self.client.post(
            reverse("task_edit", args=[self.next_task.pk]),
            {
                "name": "Maki vet",
                "scheduling_mode": "bogus",
                "target_interval_days": "7",
                "category_label": "",
                "subcategory_label": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertIn("scheduling_mode", form.errors)
        self.assertNotIn("target_interval_days", form.errors)
        self.next_task.refresh_from_db()
        self.assertEqual(
            self.next_task.scheduling_mode,
            Task.SchedulingMode.NEXT_DATE,
        )
        self.assertIsNone(self.next_task.target_interval_days)

    def test_simultaneous_duplicate_date_and_invalid_next_date_reports_both_once(self):
        duplicate_date = self.today - timedelta(days=3)
        completion = Completion.objects.create(
            task=self.next_task,
            completed_on=self.today,
            next_date=self.today + timedelta(days=5),
        )
        Completion.objects.create(
            task=self.next_task,
            completed_on=duplicate_date,
        )
        response = self.client.post(
            reverse(
                "completion_edit",
                args=[self.next_task.pk, completion.pk],
            ),
            {
                "completed_on": duplicate_date.isoformat(),
                "attributed_to": "",
                "next_date": (duplicate_date - timedelta(days=1)).isoformat(),
                "note": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(
            form.errors["completed_on"],
            ["A completion already exists on this date."],
        )
        self.assertEqual(
            form.errors["next_date"],
            ["Next date cannot be before the completion date."],
        )
        completion.refresh_from_db()
        self.assertEqual(completion.completed_on, self.today)
        self.assertEqual(completion.next_date, self.today + timedelta(days=5))


class TaskDetailNextDateHistoryTests(Slice2BaseTestCase):
    def test_blank_latest_next_date_shows_set_action_while_older_record_remains(self):
        task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        older_next = self.today - timedelta(days=2)
        older = Completion.objects.create(
            task=task,
            completed_on=self.today - timedelta(days=5),
            next_date=older_next,
        )
        latest = Completion.objects.create(
            task=task,
            completed_on=self.today,
            next_date=None,
        )
        response = self.client.get(reverse("task_detail", args=[task.pk]))
        html = response.content.decode()
        summary = html.split('class="task-summary', 1)[1].split("</section>", 1)[0]
        self.assertIn("No next date set", summary)
        self.assertIn("Set next date", summary)
        self.assertIn(
            f'href="{reverse("completion_edit", args=[task.pk, latest.pk])}"',
            summary,
        )
        self.assertNotIn("Update next date", summary)
        history = html.split('class="history-section"', 1)[1]
        self.assertEqual(history.count("Recorded next date:"), 1)
        older_card = html.split(
            f'id="completion-title-{older.pk}"', 1
        )[1].split("</article>", 1)[0]
        self.assertIn("Recorded next date:", older_card)
        self.assertIn(older_next.strftime("%b %-d, %Y"), older_card)
        latest_card = html.split(
            f'id="completion-title-{latest.pk}"', 1
        )[1].split("</article>", 1)[0]
        self.assertNotIn("Recorded next date:", latest_card)


class TargetRhythmCalendarAndUpcomingTests(TestCase):
    TODAY = date(2026, 3, 10)

    def setUp(self):
        from households.forms import TaskForm  # noqa: F401
        from unittest.mock import patch  # noqa: F401

        self.user = User.objects.create_user(
            username="slice2-rhythm-user",
            password="Slice2-rhythm-pass-42!",
        )
        self.household = Household.objects.create()
        Membership.objects.create(user=self.user, household=self.household)
        self.client.force_login(self.user)

    def test_weekly_monthly_calendar_upcoming_sort_and_archived(self):
        from unittest.mock import patch

        weekly = Task.objects.create(
            household=self.household,
            name="Weekly yard",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="3,6",
        )
        Completion.objects.create(task=weekly, completed_on=date(2026, 3, 9))
        monthly = Task.objects.create(
            household=self.household,
            name="Monthly filter",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_day=20,
        )
        Completion.objects.create(task=monthly, completed_on=date(2026, 3, 9))
        monthly_last = Task.objects.create(
            household=self.household,
            name="Monthly last",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_last_day=True,
        )
        Completion.objects.create(
            task=monthly_last, completed_on=date(2026, 3, 4)
        )
        archived = Task.objects.create(
            household=self.household,
            name="Archived weekly",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="3",
            archived_at=timezone.now(),
        )
        Completion.objects.create(task=archived, completed_on=date(2026, 3, 9))

        with patch("households.views.timezone.localdate", return_value=self.TODAY):
            calendar_response = self.client.get(reverse("calendar"))
            schedule_response = self.client.get(reverse("schedule"))

        self.assertEqual(calendar_response.status_code, 200)
        html = calendar_response.content.decode()
        self.assertIn(
            "Estimates from last completion and target rhythm, plus recorded next dates.",
            html,
        )
        upcoming = calendar_response.context["next_dates"]
        upcoming_map = {
            entry["task"].name: day["date"]
            for day in upcoming
            for entry in day["entries"]
        }
        self.assertEqual(upcoming_map["Weekly yard"], date(2026, 3, 11))
        self.assertEqual(upcoming_map["Monthly filter"], date(2026, 3, 20))
        self.assertNotIn("Archived weekly", upcoming_map)
        self.assertEqual(upcoming_map["Monthly last"], date(2026, 3, 31))
        self.assertIn("Weekly yard", html)
        self.assertIn("Monthly filter", html)

        remaining = schedule_response.context["remaining_tasks"]
        self.assertEqual(
            [task.name for task in remaining],
            ["Weekly yard", "Monthly filter", "Monthly last"],
        )
        schedule_html = schedule_response.content.decode()
        self.assertIn("Target: Weekly on Wed, Sat", schedule_html)
        self.assertIn("Target: Monthly on the 20th", schedule_html)
        self.assertIn("Target: Monthly on last day", schedule_html)
        self.assertIn("Suggested dates are estimates, not deadlines.", schedule_html)
