import hashlib
import json
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from households.models import (
    Completion,
    CompletionRevision,
    Household,
    Invitation,
    Membership,
    Task,
    TaskCategory,
)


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
        for name in ("schedule", "household_members", "task_create", "archived_tasks"):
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
            "Back to tasks",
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
        self.assertContains(response, "Back to tasks", status_code=410)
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
        self.assertContains(detail, "Unattributed")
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
                self.assertContains(response, "Back to tasks")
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
                self.assertContains(response, "Back to tasks")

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
        self.assertContains(unfiltered, "Every active task has a suggested date.")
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
        self.assertContains(schedule, "Not enough history")
        self.assertNotContains(schedule, "Not enough history (0 dates)")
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
        self.assertIn("homecycle-static-v4", response.content.decode())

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
        self.assertContains(response, "Another date")
        self.assertContains(response, "View history")
        self.assertContains(response, reverse("completion_create", args=[self.task.pk]))
        self.assertContains(response, "csrfmiddlewaretoken")
        self.assertContains(response, f'name="completed_on" value="{self.today.isoformat()}"')
        self.assertContains(response, f'name="attributed_to" value="{self.user.pk}"')
        self.assertContains(response, 'name="log_today" value="1"')
        self.assertContains(response, 'name="next" value="/"')
        self.assertNotIn("Log earlier date", html)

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
        self.assertContains(schedule, "Log earlier date")
        self.assertNotContains(schedule, "Log done today")
        self.assertContains(schedule, "Archive task")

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
