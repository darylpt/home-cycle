from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, TransactionTestCase

from households.forms import TaskForm
from households.models import (
    COMPLETION_NOTE_MAX_LENGTH,
    Completion,
    CompletionRevision,
    Household,
    Task,
    TaskCategory,
)


class TaskCategoryTests(TestCase):
    def setUp(self):
        self.household = Household.objects.create()
        self.other_household = Household.objects.create()

    def test_resolve_reuses_labels_within_a_household(self):
        first = TaskCategory.resolve(self.household, "Dogs", "Bath")
        second = TaskCategory.resolve(self.household, "dogs", "bath")

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(first.parent.label, "Dogs")
        self.assertEqual(
            TaskCategory.objects.filter(household=self.household).count(), 2
        )

    def test_resolve_reuses_non_ascii_casefold_labels(self):
        umlaut = TaskCategory.resolve(self.household, "Ä", None)
        lower_umlaut = TaskCategory.resolve(self.household, "ä", None)
        self.assertEqual(umlaut.pk, lower_umlaut.pk)

        subcategory = TaskCategory.resolve(self.household, "Ä", "Straße")
        same_subcategory = TaskCategory.resolve(self.household, "ä", "STRASSE")
        self.assertEqual(subcategory.pk, same_subcategory.pk)
        self.assertEqual(
            TaskCategory.objects.filter(household=self.household).count(),
            2,
        )

    def test_clean_rejects_casefold_duplicate_siblings(self):
        TaskCategory.resolve(self.household, "Ä", None)
        duplicate = TaskCategory(household=self.household, label="ä")
        with self.assertRaises(ValidationError):
            duplicate.save()

        parent = TaskCategory.objects.get(household=self.household, label="Ä")
        TaskCategory.resolve(self.household, "Ä", "Straße")
        duplicate_sub = TaskCategory(
            household=self.household,
            parent=parent,
            label="STRASSE",
        )
        with self.assertRaises(ValidationError):
            duplicate_sub.save()

        other = TaskCategory.resolve(self.other_household, "ä", None)
        self.assertEqual(other.household, self.other_household)

    def test_folded_label_is_stored_and_update_fields_keeps_it_synced(self):
        category = TaskCategory.resolve(self.household, "Straße", None)
        self.assertEqual(category.folded_label, "strasse")
        category.label = "STRASSE"
        category.save(update_fields=["label"])
        category.refresh_from_db()
        self.assertEqual(category.folded_label, "strasse")

    def test_db_unique_constraint_rejects_duplicate_folded_label(self):
        TaskCategory.objects.create(
            household=self.household,
            label="Straße",
            folded_label="strasse",
        )
        duplicate = TaskCategory(
            household=self.household,
            label="STRASSE",
            folded_label="strasse",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                super(TaskCategory, duplicate).save(force_insert=True)

    def test_resolve_keeps_categories_household_scoped(self):
        dogs = TaskCategory.resolve(self.household, "Dogs", None)
        other_dogs = TaskCategory.resolve(self.other_household, "Dogs", None)

        self.assertNotEqual(dogs.pk, other_dogs.pk)
        self.assertEqual(dogs.label, other_dogs.label)

    def test_resolve_requires_a_category_for_a_subcategory(self):
        with self.assertRaises(ValidationError):
            TaskCategory.resolve(self.household, "", "Bath")

        self.assertFalse(TaskCategory.objects.exists())

    def test_subcategory_cannot_have_a_subcategory(self):
        bath = TaskCategory.resolve(self.household, "Dogs", "Bath")
        nested = TaskCategory(household=self.household, parent=bath, label="Deep")

        with self.assertRaises(ValidationError):
            nested.save()

    def test_subcategory_must_share_its_category_household(self):
        dogs = TaskCategory.resolve(self.household, "Dogs", None)
        mismatched = TaskCategory(
            household=self.other_household,
            parent=dogs,
            label="Bath",
        )
        with self.assertRaises(ValidationError):
            mismatched.save()

    def test_category_with_children_cannot_become_a_subcategory(self):
        dogs = TaskCategory.resolve(self.household, "Dogs", None)
        TaskCategory.resolve(self.household, "Dogs", "Bath")
        animals = TaskCategory.resolve(self.household, "Animals", None)
        dogs.parent = animals

        with self.assertRaises(ValidationError):
            dogs.save()

    def test_category_with_tasks_cannot_change_household(self):
        dogs = TaskCategory.resolve(self.household, "Dogs", None)
        Task.objects.create(
            household=self.household,
            name="Feed dogs",
            category=dogs,
        )
        dogs.household = self.other_household

        with self.assertRaises(ValidationError):
            dogs.save()

    def test_category_with_children_cannot_change_household(self):
        dogs = TaskCategory.resolve(self.household, "Dogs", None)
        TaskCategory.resolve(self.household, "Dogs", "Bath")
        dogs.household = self.other_household

        with self.assertRaises(ValidationError):
            dogs.save()

    def test_task_category_must_match_household(self):
        category = TaskCategory.resolve(self.other_household, "Dogs", None)

        with self.assertRaises(ValidationError):
            Task.objects.create(
                household=self.household,
                name="Unsorted task",
                category=category,
            )

    def test_task_can_remain_unclassified(self):
        task = Task.objects.create(household=self.household, name="Unsorted task")

        self.assertIsNone(task.category)


class CompletionNoteModelTests(TestCase):
    def setUp(self):
        self.household = Household.objects.create()
        self.task = Task.objects.create(household=self.household, name="Care")

    def test_default_note_is_blank(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=date(2026, 1, 1),
        )
        self.assertEqual(completion.note, "")

    def test_save_normalizes_whitespace_and_preserves_internal_line_breaks(self):
        completion = Completion(
            task=self.task,
            completed_on=date(2026, 1, 1),
            note="  Vet said:\n  rest 2 days\n\nBring meds  ",
        )
        completion.save()
        completion.refresh_from_db()
        self.assertEqual(
            completion.note,
            "Vet said:\n  rest 2 days\n\nBring meds",
        )

        blank = Completion.objects.create(
            task=self.task,
            completed_on=date(2026, 1, 2),
            note=" \t\n ",
        )
        blank.refresh_from_db()
        self.assertEqual(blank.note, "")

    def test_clean_and_save_normalize_crlf_and_cr_line_endings(self):
        completion = Completion(
            task=self.task,
            completed_on=date(2026, 1, 1),
            note="  Line one\r\nLine two\rLine three  ",
        )
        completion.clean()
        self.assertEqual(completion.note, "Line one\nLine two\nLine three")
        completion.save()
        completion.refresh_from_db()
        self.assertEqual(completion.note, "Line one\nLine two\nLine three")

        normalized = "\n".join(["x" * 19] * 100) + "y"
        self.assertEqual(len(normalized), 2000)
        raw_crlf = normalized.replace("\n", "\r\n")
        self.assertGreater(len(raw_crlf), 2000)
        near_limit = Completion(
            task=self.task,
            completed_on=date(2026, 1, 2),
            note=raw_crlf,
        )
        near_limit.save()
        near_limit.refresh_from_db()
        self.assertEqual(near_limit.note, normalized)
        self.assertNotIn("\r", near_limit.note)

    def test_full_clean_allows_max_length_and_rejects_over_limit(self):
        max_note = Completion(
            task=self.task,
            completed_on=date(2026, 1, 1),
            note="a" * COMPLETION_NOTE_MAX_LENGTH,
        )
        max_note.full_clean()
        max_note.save()
        max_note.refresh_from_db()
        self.assertEqual(len(max_note.note), COMPLETION_NOTE_MAX_LENGTH)

        too_long = Completion(
            task=self.task,
            completed_on=date(2026, 1, 2),
            note="b" * (COMPLETION_NOTE_MAX_LENGTH + 1),
        )
        with self.assertRaises(ValidationError) as context:
            too_long.full_clean()
        self.assertIn("note", context.exception.message_dict)
        self.assertIn(
            f"at most {COMPLETION_NOTE_MAX_LENGTH} characters",
            context.exception.message_dict["note"][0],
        )
        with self.assertRaises(ValidationError):
            too_long.save()
        self.assertFalse(
            Completion.objects.filter(completed_on=date(2026, 1, 2)).exists()
        )

    def test_revision_note_defaults_and_change_properties(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=date(2026, 1, 1),
        )
        legacy = CompletionRevision.objects.create(
            completion=completion,
            previous_completed_on=date(2026, 1, 1),
            new_completed_on=date(2026, 1, 1),
        )
        self.assertEqual(legacy.previous_note, "")
        self.assertEqual(legacy.new_note, "")
        self.assertFalse(legacy.note_changed)
        self.assertFalse(legacy.has_long_note_change)

        short_change = CompletionRevision(
            completion=completion,
            previous_completed_on=date(2026, 1, 1),
            new_completed_on=date(2026, 1, 1),
            previous_note="Old",
            new_note="New",
        )
        self.assertTrue(short_change.note_changed)
        self.assertFalse(short_change.has_long_note_change)

        same_note = CompletionRevision(
            completion=completion,
            previous_completed_on=date(2026, 1, 1),
            new_completed_on=date(2026, 1, 1),
            previous_note="Same",
            new_note="Same",
        )
        self.assertFalse(same_note.note_changed)

        long_change = CompletionRevision(
            completion=completion,
            previous_completed_on=date(2026, 1, 1),
            new_completed_on=date(2026, 1, 1),
            previous_note="Old",
            new_note="L" * 81,
        )
        self.assertTrue(long_change.has_long_note_change)

        newline_change = CompletionRevision(
            completion=completion,
            previous_completed_on=date(2026, 1, 1),
            new_completed_on=date(2026, 1, 1),
            previous_note="Line one\nLine two",
            new_note="Short",
        )
        self.assertTrue(newline_change.has_long_note_change)


class TaskFormClassificationTests(TestCase):
    def setUp(self):
        self.household = Household.objects.create()

    def test_form_creates_and_reuses_category_nodes(self):
        first = TaskForm(
            {
                "name": "Maki bath",
                "category_label": "Dogs",
                "subcategory_label": "Bath",
            },
            household=self.household,
        )
        self.assertTrue(first.is_valid(), first.errors)
        task = first.save()

        second = TaskForm(
            {
                "name": "Maki vet",
                "category_label": "Dogs",
                "subcategory_label": "Veterinary",
            },
            household=self.household,
        )
        other_task = second.save()

        self.assertEqual(task.category.parent, other_task.category.parent)
        self.assertEqual(task.category.display_label, "Dogs / Bath")
        self.assertEqual(other_task.category.display_label, "Dogs / Veterinary")

    def test_form_prefills_classification_for_an_existing_task(self):
        task = Task.objects.create(
            household=self.household,
            name="Maki bath",
            category=TaskCategory.resolve(self.household, "Dogs", "Bath"),
        )

        form = TaskForm(instance=task, household=self.household)

        self.assertEqual(form.initial["category_label"], "Dogs")
        self.assertEqual(form.initial["subcategory_label"], "Bath")

    def test_form_rejects_a_subcategory_without_a_category(self):
        form = TaskForm(
            {
                "name": "Maki bath",
                "category_label": "",
                "subcategory_label": "Bath",
            },
            household=self.household,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("subcategory_label", form.errors)

    def test_clearing_both_labels_removes_the_classification(self):
        task = Task.objects.create(
            household=self.household,
            name="Maki bath",
            category=TaskCategory.resolve(self.household, "Dogs", "Bath"),
        )
        form = TaskForm(
            {"name": "Maki bath", "category_label": "", "subcategory_label": ""},
            instance=task,
            household=self.household,
        )

        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()

        self.assertIsNone(saved.category)


class TaskSchedulingModeModelTests(TestCase):
    def setUp(self):
        self.household = Household.objects.create()

    def test_scheduling_mode_defaults_to_interval(self):
        task = Task.objects.create(household=self.household, name="Care")
        self.assertEqual(task.scheduling_mode, Task.SchedulingMode.INTERVAL)
        self.assertFalse(task.uses_next_date_scheduling)

    def test_next_date_mode_without_target_interval_is_valid(self):
        task = Task.objects.create(
            household=self.household,
            name="Vet visit",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        task.full_clean()
        self.assertTrue(task.uses_next_date_scheduling)
        self.assertIsNone(task.target_interval_days)

    def test_invalid_scheduling_mode_rejected_by_clean_and_db_constraint(self):
        invalid = Task(
            household=self.household,
            name="Broken mode",
            scheduling_mode="bogus",
        )
        with self.assertRaises(ValidationError) as context:
            invalid.full_clean()
        self.assertIn("scheduling_mode", context.exception.message_dict)

        with self.assertRaises(ValidationError):
            invalid.save()
        self.assertFalse(Task.objects.filter(name="Broken mode").exists())

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Task.objects.bulk_create(
                    [
                        Task(
                            household=self.household,
                            name="Bulk broken mode",
                            scheduling_mode="bogus",
                        )
                    ]
                )

    def test_next_date_mode_with_target_interval_rejected_by_clean_and_db(self):
        invalid = Task(
            household=self.household,
            name="Vet with interval",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
            target_interval_days=5,
        )
        with self.assertRaises(ValidationError) as context:
            invalid.full_clean()
        self.assertIn("target_interval_days", context.exception.message_dict)

        with self.assertRaises(ValidationError):
            invalid.save()
        self.assertFalse(Task.objects.filter(name="Vet with interval").exists())

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Task.objects.bulk_create(
                    [
                        Task(
                            household=self.household,
                            name="Bulk next date with interval",
                            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
                            target_interval_days=5,
                        )
                    ]
                )


class CompletionNextDateModelTests(TestCase):
    def setUp(self):
        self.household = Household.objects.create()
        self.task = Task.objects.create(household=self.household, name="Care")

    def test_next_date_defaults_to_none(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=date(2026, 1, 1),
        )
        self.assertIsNone(completion.next_date)

    def test_next_date_equal_and_after_completed_on_allowed_including_date_max(self):
        equal = Completion.objects.create(
            task=self.task,
            completed_on=date(2026, 1, 10),
            next_date=date(2026, 1, 10),
        )
        overdue = Completion.objects.create(
            task=self.task,
            completed_on=date(2026, 1, 1),
            next_date=date(2026, 1, 5),
        )
        maximum = Completion.objects.create(
            task=self.task,
            completed_on=date(2026, 1, 2),
            next_date=date.max,
        )
        equal.full_clean()
        overdue.full_clean()
        maximum.full_clean()
        self.assertEqual(equal.next_date, date(2026, 1, 10))
        self.assertEqual(overdue.next_date, date(2026, 1, 5))
        self.assertEqual(maximum.next_date, date.max)

    def test_next_date_before_completed_on_rejected_by_clean_and_db(self):
        invalid = Completion(
            task=self.task,
            completed_on=date(2026, 1, 10),
            next_date=date(2026, 1, 9),
        )
        with self.assertRaises(ValidationError) as context:
            invalid.full_clean()
        self.assertIn("next_date", context.exception.message_dict)
        self.assertIn(
            "Next date cannot be before the completion date.",
            context.exception.message_dict["next_date"][0],
        )

        with self.assertRaises(ValidationError):
            invalid.save()
        self.assertFalse(Completion.objects.exists())

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Completion.objects.bulk_create(
                    [
                        Completion(
                            task=self.task,
                            completed_on=date(2026, 2, 10),
                            next_date=date(2026, 2, 9),
                        )
                    ]
                )

    def test_interval_task_completion_can_preserve_next_date(self):
        completion = Completion.objects.create(
            task=self.task,
            completed_on=date(2026, 1, 10),
            next_date=date(2026, 1, 20),
        )
        completion.full_clean()
        self.assertEqual(completion.next_date, date(2026, 1, 20))


class CompletionRevisionNextDateTests(TestCase):
    def setUp(self):
        self.household = Household.objects.create()
        self.task = Task.objects.create(household=self.household, name="Care")
        self.completion = Completion.objects.create(
            task=self.task,
            completed_on=date(2026, 1, 1),
        )

    def test_next_date_fields_default_to_none_for_legacy_revisions(self):
        legacy = CompletionRevision.objects.create(
            completion=self.completion,
            previous_completed_on=date(2026, 1, 1),
            new_completed_on=date(2026, 1, 2),
        )
        self.assertIsNone(legacy.previous_next_date)
        self.assertIsNone(legacy.new_next_date)
        self.assertFalse(legacy.next_date_changed)

    def test_next_date_changed_matrix(self):
        cases = (
            (None, None, False),
            (date(2026, 2, 1), date(2026, 2, 1), False),
            (None, date(2026, 2, 1), True),
            (date(2026, 2, 1), None, True),
            (date(2026, 2, 1), date(2026, 2, 2), True),
        )
        for previous, new, expected in cases:
            with self.subTest(previous=previous, new=new):
                revision = CompletionRevision(
                    completion=self.completion,
                    previous_completed_on=date(2026, 1, 1),
                    new_completed_on=date(2026, 1, 1),
                    previous_next_date=previous,
                    new_next_date=new,
                )
                self.assertEqual(revision.next_date_changed, expected)


class TaskFormSchedulingTests(TestCase):
    def setUp(self):
        self.household = Household.objects.create()

    def test_form_creates_next_date_task_and_clears_leftover_target_interval(self):
        for leftover in ("5", "not-a-number"):
            with self.subTest(leftover=leftover):
                form = TaskForm(
                    {
                        "name": f"Maki vet {leftover}",
                        "scheduling_mode": Task.SchedulingMode.NEXT_DATE,
                        "target_interval_days": leftover,
                    },
                    household=self.household,
                )
                self.assertTrue(form.is_valid(), form.errors)
                self.assertNotIn("target_interval_days", form.errors)
                task = form.save()
                task.refresh_from_db()
                self.assertEqual(
                    task.scheduling_mode,
                    Task.SchedulingMode.NEXT_DATE,
                )
                self.assertIsNone(task.target_interval_days)

    def test_form_defaults_to_interval_when_mode_omitted(self):
        form = TaskForm(
            {"name": "Maki bath", "target_interval_days": "7"},
            household=self.household,
        )
        self.assertTrue(form.is_valid(), form.errors)
        task = form.save()
        self.assertEqual(task.scheduling_mode, Task.SchedulingMode.INTERVAL)
        self.assertEqual(task.target_interval_days, 7)

    def test_switching_existing_interval_task_to_next_date_clears_interval(self):
        task = Task.objects.create(
            household=self.household,
            name="Maki bath",
            target_interval_days=7,
        )
        form = TaskForm(
            {
                "name": "Maki bath",
                "scheduling_mode": Task.SchedulingMode.NEXT_DATE,
                "target_interval_days": "7",
            },
            instance=task,
            household=self.household,
        )
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        saved.refresh_from_db()
        self.assertEqual(saved.scheduling_mode, Task.SchedulingMode.NEXT_DATE)
        self.assertIsNone(saved.target_interval_days)

    def test_switching_next_date_task_to_interval_allows_target_interval(self):
        task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        form = TaskForm(
            {
                "name": "Maki vet",
                "scheduling_mode": Task.SchedulingMode.INTERVAL,
                "target_interval_days": "14",
            },
            instance=task,
            household=self.household,
        )
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        saved.refresh_from_db()
        self.assertEqual(saved.scheduling_mode, Task.SchedulingMode.INTERVAL)
        self.assertEqual(saved.target_interval_days, 14)

    def test_omitted_mode_preserves_existing_next_date_mode_on_edit(self):
        task = Task.objects.create(
            household=self.household,
            name="Maki vet",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        form = TaskForm(
            {"name": "Maki vet updated"},
            instance=task,
            household=self.household,
        )
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        saved.refresh_from_db()
        self.assertEqual(saved.scheduling_mode, Task.SchedulingMode.NEXT_DATE)
        self.assertEqual(saved.name, "Maki vet updated")

    def test_invalid_scheduling_mode_rejected(self):
        form = TaskForm(
            {"name": "Broken", "scheduling_mode": "bogus"},
            household=self.household,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("scheduling_mode", form.errors)
        self.assertFalse(Task.objects.filter(name="Broken").exists())

    def test_scheduling_mode_field_uses_radio_widget_and_field_order(self):
        form = TaskForm(household=self.household)
        self.assertEqual(
            list(form.fields),
            [
                "name",
                "scheduling_mode",
                "target_rhythm",
                "rhythm_weekdays",
                "rhythm_month_day",
                "target_interval_days",
                "category_label",
                "subcategory_label",
            ],
        )
        field = form.fields["scheduling_mode"]
        self.assertEqual(field.widget.input_type, "radio")
        self.assertFalse(field.required)
        self.assertEqual(field.label, "Scheduling mode")
        self.assertEqual(
            list(field.choices),
            list(Task.SchedulingMode.choices),
        )


class TargetRhythmHelperTests(TestCase):
    def setup_task(self, **overrides):
        values = {"household": Household.objects.create(), "name": "Rhythm task"}
        values.update(overrides)
        return Task.objects.create(**values)

    def test_normalize_target_weekdays_valid_and_invalid(self):
        from households.models import normalize_target_weekdays

        cases = (
            (None, ""),
            ("", ""),
            ("1", "1"),
            ("3,1,3", "1,3"),
            (" 2 , 7 ", "2,7"),
            ([3, 1, 3], "1,3"),
            (["7", "2"], "2,7"),
            ((5, 4), "4,5"),
            ("1,2,3,4,5,6,7", "1,2,3,4,5,6,7"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(normalize_target_weekdays(value), expected)
        for invalid in (
            True,
            False,
            0,
            8,
            "0",
            "8",
            "abc",
            "²",
            "³",
            "١",
            "1,,3",
            [1, True],
            [1, 9],
            [None],
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValidationError):
                    normalize_target_weekdays(invalid)

    def test_format_ordinal(self):
        from households.models import format_ordinal

        expected = {
            1: "1st",
            2: "2nd",
            3: "3rd",
            4: "4th",
            11: "11th",
            12: "12th",
            13: "13th",
            15: "15th",
            20: "20th",
            21: "21st",
            22: "22nd",
            23: "23rd",
            28: "28th",
        }
        for number, label in expected.items():
            with self.subTest(number=number):
                self.assertEqual(format_ordinal(number), label)

    def test_format_target_rhythm_full_matrix(self):
        from households.models import format_target_rhythm

        household = Household.objects.create()
        task = Task(household=household, name="Format")
        task.scheduling_mode = Task.SchedulingMode.NEXT_DATE
        self.assertEqual(format_target_rhythm(task), "")

        task = Task(
            household=household,
            name="Daily",
            target_rhythm=Task.TargetRhythm.DAILY,
        )
        self.assertEqual(format_target_rhythm(task), "Every day")

        for days, expected in (
            (1, "Every day"),
            (2, "Every 2 days"),
            (10, "Every 10 days"),
            (45, "Every 45 days"),
        ):
            with self.subTest(days=days):
                task = Task(
                    household=household,
                    name="N days",
                    target_rhythm=Task.TargetRhythm.EVERY_N_DAYS,
                    target_interval_days=days,
                )
                self.assertEqual(format_target_rhythm(task), expected)

        full_names = (
            "Monday",
            "Tuesday",
            "Wednesday",
            "Thursday",
            "Friday",
            "Saturday",
            "Sunday",
        )
        for index, full_name in enumerate(full_names, start=1):
            with self.subTest(single_weekday=full_name):
                task = Task(
                    household=household,
                    name="Weekly",
                    target_rhythm=Task.TargetRhythm.WEEKLY,
                    target_weekdays=str(index),
                )
                self.assertEqual(format_target_rhythm(task), f"Every {full_name}")

        for raw, expected in (
            ("1,3,5", "Weekly on Mon, Wed, Fri"),
            ("5,1,3", "Weekly on Mon, Wed, Fri"),
            ("2,4,6,7", "Weekly on Tue, Thu, Sat, Sun"),
            ("1,2,3,4,5,6,7", "Weekly on Mon, Tue, Wed, Thu, Fri, Sat, Sun"),
        ):
            with self.subTest(weekdays=raw):
                task = Task(
                    household=household,
                    name="Multi weekly",
                    target_rhythm=Task.TargetRhythm.WEEKLY,
                    target_weekdays=raw,
                )
                self.assertEqual(format_target_rhythm(task), expected)

        task = Task(
            household=household,
            name="Monthly last",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_last_day=True,
        )
        self.assertEqual(format_target_rhythm(task), "Monthly on last day")
        for day in range(1, 29):
            with self.subTest(month_day=day):
                task = Task(
                    household=household,
                    name="Monthly day",
                    target_rhythm=Task.TargetRhythm.MONTHLY,
                    target_month_day=day,
                )
                from households.models import format_ordinal

                self.assertEqual(
                    format_target_rhythm(task),
                    f"Monthly on the {format_ordinal(day)}",
                )

        task = Task(
            household=household,
            name="No target",
            target_rhythm=Task.TargetRhythm.NONE,
        )
        self.assertEqual(format_target_rhythm(task), "No target interval")

    def test_task_properties_and_backward_compatibility(self):
        household = Household.objects.create()
        custom = Task.objects.create(
            household=household,
            name="Legacy interval",
            target_interval_days=7,
        )
        self.assertEqual(custom.target_rhythm, Task.TargetRhythm.EVERY_N_DAYS)
        self.assertEqual(custom.target_interval_days, 7)
        self.assertTrue(custom.has_target_rhythm)
        self.assertEqual(custom.fixed_target_interval_days, 7)
        self.assertEqual(custom.target_weekday_list, [])

        one = Task.objects.create(
            household=household,
            name="Legacy one",
            target_interval_days=1,
        )
        self.assertEqual(one.target_rhythm, Task.TargetRhythm.EVERY_N_DAYS)
        self.assertEqual(one.target_interval_days, 1)
        self.assertEqual(one.fixed_target_interval_days, 1)

        daily = Task.objects.create(
            household=household,
            name="Daily",
            target_rhythm=Task.TargetRhythm.DAILY,
        )
        self.assertEqual(daily.fixed_target_interval_days, 1)
        self.assertIsNone(daily.target_interval_days)

        weekly = Task.objects.create(
            household=household,
            name="Weekly",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="5, 1,3,1",
        )
        self.assertEqual(weekly.target_weekdays, "1,3,5")
        self.assertEqual(weekly.target_weekday_list, [1, 3, 5])
        self.assertIsNone(weekly.fixed_target_interval_days)

        monthly = Task.objects.create(
            household=household,
            name="Monthly",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_day=15,
        )
        self.assertIsNone(monthly.fixed_target_interval_days)

        none = Task.objects.create(household=household, name="None target")
        self.assertEqual(none.target_rhythm, Task.TargetRhythm.NONE)
        self.assertFalse(none.has_target_rhythm)
        self.assertIsNone(none.fixed_target_interval_days)

        next_date = Task.objects.create(
            household=household,
            name="Next date",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        self.assertFalse(next_date.has_target_rhythm)
        self.assertIsNone(next_date.fixed_target_interval_days)

    def test_update_fields_auto_promotes_rhythm_and_normalizes_weekdays(self):
        household = Household.objects.create()
        task = Task.objects.create(household=household, name="Update fields")
        task.target_interval_days = 5
        task.save(update_fields=["target_interval_days"])
        task.refresh_from_db()
        self.assertEqual(task.target_interval_days, 5)
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.EVERY_N_DAYS)

        weekly = Task.objects.create(
            household=household,
            name="Weekly normalize",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="1",
        )
        weekly.target_weekdays = "5,3"
        weekly.save(update_fields=["target_weekdays"])
        weekly.refresh_from_db()
        self.assertEqual(weekly.target_weekdays, "3,5")

    def test_constraints_reject_invalid_combinations_via_bulk_create(self):
        household = Household.objects.create()
        invalid_tasks = (
            {"name": "Bad rhythm", "target_rhythm": "bogus"},
            {
                "name": "Next with rhythm",
                "scheduling_mode": "next_date",
                "target_rhythm": "daily",
            },
            {
                "name": "None with interval",
                "target_rhythm": "none",
                "target_interval_days": 5,
            },
            {
                "name": "Daily with interval",
                "target_rhythm": "daily",
                "target_interval_days": 1,
            },
            {
                "name": "Weekly empty",
                "target_rhythm": "weekly",
                "target_weekdays": "",
            },
            {
                "name": "Weekly with interval",
                "target_rhythm": "weekly",
                "target_weekdays": "1",
                "target_interval_days": 7,
            },
            {
                "name": "Monthly empty",
                "target_rhythm": "monthly",
            },
            {
                "name": "Monthly day and last",
                "target_rhythm": "monthly",
                "target_month_day": 15,
                "target_month_last_day": True,
            },
            {
                "name": "Monthly day 29",
                "target_rhythm": "monthly",
                "target_month_day": 29,
            },
            {
                "name": "Every N without interval",
                "target_rhythm": "every_n_days",
            },
            {
                "name": "Every N stale month day",
                "target_rhythm": "every_n_days",
                "target_interval_days": 7,
                "target_month_day": 15,
            },
        )
        for values in invalid_tasks:
            with self.subTest(values=values):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        Task.objects.bulk_create(
                            [Task(household=household, **values)]
                        )

    def test_clean_rejects_inconsistent_rhythm_fields(self):
        household = Household.objects.create()
        cases = (
            (
                {
                    "scheduling_mode": Task.SchedulingMode.NEXT_DATE,
                    "target_rhythm": Task.TargetRhythm.WEEKLY,
                    "target_weekdays": "1",
                },
                "target_rhythm",
            ),
            (
                {"target_rhythm": "bogus"},
                "target_rhythm",
            ),
            (
                {
                    "target_rhythm": Task.TargetRhythm.WEEKLY,
                    "target_weekdays": "",
                },
                "target_weekdays",
            ),
            (
                {
                    "target_rhythm": Task.TargetRhythm.WEEKLY,
                    "target_weekdays": "1,9",
                },
                "target_weekdays",
            ),
            (
                {"target_rhythm": Task.TargetRhythm.MONTHLY},
                "target_month_day",
            ),
            (
                {
                    "target_rhythm": Task.TargetRhythm.MONTHLY,
                    "target_month_day": 15,
                    "target_month_last_day": True,
                },
                "target_month_day",
            ),
            (
                {"target_rhythm": Task.TargetRhythm.EVERY_N_DAYS},
                "target_interval_days",
            ),
            (
                {
                    "target_rhythm": Task.TargetRhythm.DAILY,
                    "target_interval_days": 3,
                },
                "target_interval_days",
            ),
        )
        for values, error_key in cases:
            with self.subTest(values=values):
                task = Task(household=household, name="Invalid", **values)
                with self.assertRaises(ValidationError) as context:
                    task.full_clean()
                self.assertIn(error_key, context.exception.message_dict)


class TargetRhythmDateAlgorithmTests(TestCase):
    def setUp(self):
        self.household = Household.objects.create()

    def task(self, **overrides):
        values = {"household": self.household, "name": "Date math"}
        values.update(overrides)
        return Task.objects.create(**values)

    def test_no_completion_and_next_date_return_none(self):
        from households.models import compute_suggested_date

        daily = self.task(target_rhythm=Task.TargetRhythm.DAILY)
        self.assertIsNone(compute_suggested_date(daily, None))
        next_date = self.task(
            scheduling_mode=Task.SchedulingMode.NEXT_DATE
        )
        self.assertIsNone(
            compute_suggested_date(next_date, date(2026, 1, 1))
        )
        none = self.task()
        self.assertIsNone(compute_suggested_date(none, date(2026, 1, 1)))

    def test_daily_and_every_n_days_and_date_max(self):
        from households.models import compute_suggested_date

        daily = self.task(target_rhythm=Task.TargetRhythm.DAILY)
        self.assertEqual(
            compute_suggested_date(daily, date(2026, 3, 10)),
            date(2026, 3, 11),
        )
        self.assertEqual(
            compute_suggested_date(daily, date(9999, 12, 30)),
            date(9999, 12, 31),
        )
        self.assertIsNone(compute_suggested_date(daily, date.max))

        custom = self.task(
            target_rhythm=Task.TargetRhythm.EVERY_N_DAYS,
            target_interval_days=10,
        )
        self.assertEqual(
            compute_suggested_date(custom, date(2026, 12, 25)),
            date(2027, 1, 4),
        )
        self.assertEqual(
            compute_suggested_date(custom, date(9999, 12, 21)),
            date(9999, 12, 31),
        )
        self.assertIsNone(compute_suggested_date(custom, date(9999, 12, 22)))
        self.assertIsNone(compute_suggested_date(custom, date.max))
        one = self.task(
            target_rhythm=Task.TargetRhythm.EVERY_N_DAYS,
            target_interval_days=1,
        )
        self.assertEqual(
            compute_suggested_date(one, date(2026, 1, 1)),
            date(2026, 1, 2),
        )

    def test_weekly_single_and_multiple_weekdays(self):
        from households.models import compute_suggested_date

        sunday_only = self.task(
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="7",
        )
        # 2026-01-04 is Sunday; next Sunday strictly after is +7.
        self.assertEqual(date(2026, 1, 4).isoweekday(), 7)
        self.assertEqual(
            compute_suggested_date(sunday_only, date(2026, 1, 4)),
            date(2026, 1, 11),
        )
        # Same weekday +7 for every weekday.
        for weekday in range(1, 8):
            task = self.task(
                name=f"Weekday {weekday}",
                target_rhythm=Task.TargetRhythm.WEEKLY,
                target_weekdays=str(weekday),
            )
            start = date(2026, 1, 5)  # Monday
            last = start + timedelta(days=weekday - 1)
            self.assertEqual(
                compute_suggested_date(task, last),
                last + timedelta(days=7),
            )

        mon_wed = self.task(
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="1,3",
        )
        # Saturday 2026-01-03 -> Monday 2026-01-05 (+2).
        self.assertEqual(date(2026, 1, 3).isoweekday(), 6)
        self.assertEqual(
            compute_suggested_date(mon_wed, date(2026, 1, 3)),
            date(2026, 1, 5),
        )
        # Monday -> Wednesday (+2).
        self.assertEqual(
            compute_suggested_date(mon_wed, date(2026, 1, 5)),
            date(2026, 1, 7),
        )
        # Wednesday -> next Monday (+5).
        self.assertEqual(
            compute_suggested_date(mon_wed, date(2026, 1, 7)),
            date(2026, 1, 12),
        )
        # Monday with later listed weekday also resolves to Wednesday.
        self.assertEqual(
            compute_suggested_date(mon_wed, date(2026, 1, 5)),
            date(2026, 1, 7),
        )

        fri_mon_wed = self.task(
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="1,3,5",
        )
        self.assertEqual(
            compute_suggested_date(fri_mon_wed, date(2026, 1, 9)),
            date(2026, 1, 12),
        )
        # Year boundary: Wed 2025-12-31 -> Fri 2026-01-02.
        self.assertEqual(
            compute_suggested_date(fri_mon_wed, date(2025, 12, 31)),
            date(2026, 1, 2),
        )

        sunday = self.task(
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="7",
        )
        self.assertIsNone(
            compute_suggested_date(sunday, date(9999, 12, 31))
        )
        self.assertIsNone(compute_suggested_date(sunday, date.max))

    def test_monthly_fixed_day_before_on_after_and_rollover(self):
        from households.models import compute_suggested_date

        monthly = self.task(
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_day=15,
        )
        self.assertEqual(
            compute_suggested_date(monthly, date(2026, 3, 10)),
            date(2026, 3, 15),
        )
        self.assertEqual(
            compute_suggested_date(monthly, date(2026, 3, 15)),
            date(2026, 4, 15),
        )
        self.assertEqual(
            compute_suggested_date(monthly, date(2026, 3, 20)),
            date(2026, 4, 15),
        )
        self.assertEqual(
            compute_suggested_date(monthly, date(2025, 12, 15)),
            date(2026, 1, 15),
        )
        self.assertEqual(
            compute_suggested_date(monthly, date(2025, 12, 16)),
            date(2026, 1, 15),
        )
        self.assertEqual(
            compute_suggested_date(monthly, date(9999, 12, 10)),
            date(9999, 12, 15),
        )
        self.assertIsNone(
            compute_suggested_date(monthly, date(9999, 12, 15))
        )
        self.assertIsNone(compute_suggested_date(monthly, date.max))

        for day in range(1, 29):
            task = self.task(
                name=f"Monthly day {day}",
                target_rhythm=Task.TargetRhythm.MONTHLY,
                target_month_day=day,
            )
            last = date(2026, 1, day)
            self.assertEqual(
                compute_suggested_date(task, last),
                date(2026, 2, day),
            )
            if day == 1:
                self.assertEqual(
                    compute_suggested_date(task, date(2026, 1, 31)),
                    date(2026, 2, 1),
                )
            else:
                self.assertEqual(
                    compute_suggested_date(
                        task, date(2026, 2, day - 1)
                    ),
                    date(2026, 2, day),
                )

    def test_monthly_last_day_leap_nonleap_and_rollover(self):
        from households.models import compute_suggested_date

        last_day = self.task(
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_last_day=True,
        )
        cases = (
            (date(2024, 2, 10), date(2024, 2, 29)),
            (date(2025, 2, 10), date(2025, 2, 28)),
            (date(2024, 1, 31), date(2024, 2, 29)),
            (date(2025, 1, 31), date(2025, 2, 28)),
            (date(2024, 2, 29), date(2024, 3, 31)),
            (date(2025, 2, 28), date(2025, 3, 31)),
            (date(2025, 4, 30), date(2025, 5, 31)),
            (date(2025, 12, 31), date(2026, 1, 31)),
            (date(2025, 12, 30), date(2025, 12, 31)),
            (date(9999, 12, 30), date(9999, 12, 31)),
        )
        for last, expected in cases:
            with self.subTest(last=last):
                self.assertEqual(
                    compute_suggested_date(last_day, last),
                    expected,
                )
        self.assertIsNone(
            compute_suggested_date(last_day, date(9999, 12, 31))
        )
        self.assertIsNone(compute_suggested_date(last_day, date.max))


class TaskTargetRhythmFormTests(TestCase):
    def setUp(self):
        self.household = Household.objects.create()

    def base_data(self, **overrides):
        data = {
            "name": "Rhythm task",
            "scheduling_mode": Task.SchedulingMode.INTERVAL,
            "category_label": "",
            "subcategory_label": "",
        }
        data.update(overrides)
        return data

    def test_rhythm_required_and_invalid_rejected(self):
        blank = TaskForm(
            self.base_data(target_rhythm=""), household=self.household
        )
        self.assertFalse(blank.is_valid())
        self.assertEqual(
            blank.errors["target_rhythm"], ["Choose a target rhythm."]
        )
        invalid = TaskForm(
            self.base_data(target_rhythm="bogus"), household=self.household
        )
        self.assertFalse(invalid.is_valid())
        self.assertIn("target_rhythm", invalid.errors)
        self.assertFalse(Task.objects.exists())

    def test_daily_saves_and_clears_stale_subfields(self):
        form = TaskForm(
            self.base_data(
                target_rhythm=Task.TargetRhythm.DAILY,
                rhythm_weekdays=["1", "3"],
                rhythm_month_day="15",
                target_interval_days="7",
            ),
            household=self.household,
        )
        self.assertTrue(form.is_valid(), form.errors)
        task = form.save()
        task.refresh_from_db()
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.DAILY)
        self.assertIsNone(task.target_interval_days)
        self.assertEqual(task.target_weekdays, "")
        self.assertIsNone(task.target_month_day)
        self.assertFalse(task.target_month_last_day)

    def test_weekly_requires_weekday_and_canonicalizes(self):
        empty = TaskForm(
            self.base_data(target_rhythm=Task.TargetRhythm.WEEKLY),
            household=self.household,
        )
        self.assertFalse(empty.is_valid())
        self.assertEqual(
            empty.errors["rhythm_weekdays"],
            ["Choose at least one weekday."],
        )
        for invalid_values in (["0"], ["8"], ["mon"], ["1", "9"]):
            with self.subTest(values=invalid_values):
                invalid = TaskForm(
                    self.base_data(
                        target_rhythm=Task.TargetRhythm.WEEKLY,
                        rhythm_weekdays=invalid_values,
                    ),
                    household=self.household,
                )
                self.assertFalse(invalid.is_valid())
                self.assertIn("rhythm_weekdays", invalid.errors)

        valid = TaskForm(
            self.base_data(
                name="Weekly multi",
                target_rhythm=Task.TargetRhythm.WEEKLY,
                rhythm_weekdays=["5", "1", "5", "3"],
                rhythm_month_day="15",
                target_interval_days="7",
            ),
            household=self.household,
        )
        self.assertTrue(valid.is_valid(), valid.errors)
        task = valid.save()
        task.refresh_from_db()
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.WEEKLY)
        self.assertEqual(task.target_weekdays, "1,3,5")
        self.assertIsNone(task.target_interval_days)
        self.assertIsNone(task.target_month_day)
        self.assertFalse(task.target_month_last_day)

    def test_monthly_valid_invalid_and_last_day(self):
        blank = TaskForm(
            self.base_data(target_rhythm=Task.TargetRhythm.MONTHLY),
            household=self.household,
        )
        self.assertFalse(blank.is_valid())
        self.assertEqual(
            blank.errors["rhythm_month_day"],
            ["Choose a day of the month or last day."],
        )
        for invalid_value in ("0", "29", "31", "abc"):
            with self.subTest(value=invalid_value):
                invalid = TaskForm(
                    self.base_data(
                        target_rhythm=Task.TargetRhythm.MONTHLY,
                        rhythm_month_day=invalid_value,
                    ),
                    household=self.household,
                )
                self.assertFalse(invalid.is_valid())
                self.assertIn("rhythm_month_day", invalid.errors)

        for day in (1, 15, 28):
            with self.subTest(day=day):
                form = TaskForm(
                    self.base_data(
                        name=f"Monthly {day}",
                        target_rhythm=Task.TargetRhythm.MONTHLY,
                        rhythm_month_day=str(day),
                    ),
                    household=self.household,
                )
                self.assertTrue(form.is_valid(), form.errors)
                task = form.save()
                task.refresh_from_db()
                self.assertEqual(
                    task.target_rhythm, Task.TargetRhythm.MONTHLY
                )
                self.assertEqual(task.target_month_day, day)
                self.assertFalse(task.target_month_last_day)
                self.assertEqual(task.target_weekdays, "")

        last = TaskForm(
            self.base_data(
                name="Monthly last",
                target_rhythm=Task.TargetRhythm.MONTHLY,
                rhythm_month_day="last",
                target_interval_days="7",
            ),
            household=self.household,
        )
        self.assertTrue(last.is_valid(), last.errors)
        task = last.save()
        task.refresh_from_db()
        self.assertIsNone(task.target_month_day)
        self.assertTrue(task.target_month_last_day)
        self.assertIsNone(task.target_interval_days)

    def test_every_n_days_validation_and_save(self):
        for invalid_value in ("", "0", "-1", "abc", "1.5"):
            with self.subTest(value=invalid_value):
                form = TaskForm(
                    self.base_data(
                        target_rhythm=Task.TargetRhythm.EVERY_N_DAYS,
                        target_interval_days=invalid_value,
                    ),
                    household=self.household,
                )
                self.assertFalse(form.is_valid())
                self.assertIn("target_interval_days", form.errors)
                self.assertIn(
                    "Enter a whole number of days of 1 or more.",
                    form.errors["target_interval_days"][0],
                )

        for days in (1, 10):
            with self.subTest(days=days):
                form = TaskForm(
                    self.base_data(
                        name=f"Every {days}",
                        target_rhythm=Task.TargetRhythm.EVERY_N_DAYS,
                        target_interval_days=str(days),
                        rhythm_month_day="15",
                        rhythm_weekdays=["1"],
                    ),
                    household=self.household,
                )
                self.assertTrue(form.is_valid(), form.errors)
                task = form.save()
                task.refresh_from_db()
                self.assertEqual(
                    task.target_rhythm, Task.TargetRhythm.EVERY_N_DAYS
                )
                self.assertEqual(task.target_interval_days, days)
                self.assertEqual(task.target_weekdays, "")
                self.assertIsNone(task.target_month_day)
                self.assertFalse(task.target_month_last_day)

    def test_no_target_clears_all_rhythm_fields(self):
        form = TaskForm(
            self.base_data(
                target_rhythm=Task.TargetRhythm.NONE,
                rhythm_weekdays=["1"],
                rhythm_month_day="15",
                target_interval_days="7",
            ),
            household=self.household,
        )
        self.assertTrue(form.is_valid(), form.errors)
        task = form.save()
        task.refresh_from_db()
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.NONE)
        self.assertIsNone(task.target_interval_days)
        self.assertEqual(task.target_weekdays, "")
        self.assertIsNone(task.target_month_day)
        self.assertFalse(task.target_month_last_day)

    def test_no_js_stale_inactive_subpanel_values_are_ignored(self):
        for rhythm, stale in (
            (
                Task.TargetRhythm.DAILY,
                {
                    "rhythm_weekdays": ["8"],
                    "rhythm_month_day": "29",
                    "target_interval_days": "abc",
                },
            ),
            (
                Task.TargetRhythm.WEEKLY,
                {
                    "rhythm_weekdays": ["1", "3"],
                    "rhythm_month_day": "29",
                    "target_interval_days": "0",
                },
            ),
            (
                Task.TargetRhythm.MONTHLY,
                {
                    "rhythm_weekdays": ["99"],
                    "rhythm_month_day": "15",
                    "target_interval_days": "abc",
                },
            ),
            (
                Task.TargetRhythm.EVERY_N_DAYS,
                {
                    "rhythm_weekdays": ["99"],
                    "rhythm_month_day": "29",
                    "target_interval_days": "10",
                },
            ),
            (
                Task.TargetRhythm.NONE,
                {
                    "rhythm_weekdays": ["99"],
                    "rhythm_month_day": "29",
                    "target_interval_days": "abc",
                },
            ),
        ):
            with self.subTest(rhythm=rhythm):
                form = TaskForm(
                    self.base_data(
                        name=f"Stale {rhythm}",
                        target_rhythm=rhythm,
                        **stale,
                    ),
                    household=self.household,
                )
                self.assertTrue(form.is_valid(), form.errors)
                task = form.save()
                task.refresh_from_db()
                self.assertEqual(task.target_rhythm, rhythm)

    def test_next_date_clears_and_ignores_stale_rhythm_fields(self):
        for stale in (
            {
                "target_rhythm": Task.TargetRhythm.WEEKLY,
                "rhythm_weekdays": [],
                "rhythm_month_day": "29",
                "target_interval_days": "abc",
            },
            {
                "target_rhythm": "bogus",
                "rhythm_weekdays": ["1"],
                "rhythm_month_day": "15",
                "target_interval_days": "7",
            },
        ):
            with self.subTest(stale=stale):
                form = TaskForm(
                    self.base_data(
                        name="Next date stale",
                        scheduling_mode=Task.SchedulingMode.NEXT_DATE,
                        **stale,
                    ),
                    household=self.household,
                )
                self.assertTrue(form.is_valid(), form.errors)
                for field_name in (
                    "target_rhythm",
                    "rhythm_weekdays",
                    "rhythm_month_day",
                    "target_interval_days",
                ):
                    self.assertNotIn(field_name, form.errors)
                task = form.save()
                task.refresh_from_db()
                self.assertEqual(
                    task.scheduling_mode, Task.SchedulingMode.NEXT_DATE
                )
                self.assertEqual(task.target_rhythm, Task.TargetRhythm.NONE)
                self.assertIsNone(task.target_interval_days)
                self.assertEqual(task.target_weekdays, "")
                self.assertIsNone(task.target_month_day)
                self.assertFalse(task.target_month_last_day)

    def test_switching_next_date_back_to_interval_saves_new_rhythm(self):
        task = Task.objects.create(
            household=self.household,
            name="Next then weekly",
            scheduling_mode=Task.SchedulingMode.NEXT_DATE,
        )
        form = TaskForm(
            self.base_data(
                name="Next then weekly",
                scheduling_mode=Task.SchedulingMode.INTERVAL,
                target_rhythm=Task.TargetRhythm.WEEKLY,
                rhythm_weekdays=["1", "4"],
            ),
            instance=task,
            household=self.household,
        )
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        saved.refresh_from_db()
        self.assertEqual(saved.scheduling_mode, Task.SchedulingMode.INTERVAL)
        self.assertEqual(saved.target_rhythm, Task.TargetRhythm.WEEKLY)
        self.assertEqual(saved.target_weekdays, "1,4")

    def test_edit_prefills_initial_rhythm_values(self):
        monthly = Task.objects.create(
            household=self.household,
            name="Monthly edit",
            target_rhythm=Task.TargetRhythm.MONTHLY,
            target_month_last_day=True,
        )
        form = TaskForm(instance=monthly, household=self.household)
        self.assertEqual(
            form.initial["target_rhythm"], Task.TargetRhythm.MONTHLY
        )
        self.assertEqual(form.initial["rhythm_month_day"], "last")

        weekly = Task.objects.create(
            household=self.household,
            name="Weekly edit",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="1,5",
        )
        form = TaskForm(instance=weekly, household=self.household)
        self.assertEqual(form.initial["rhythm_weekdays"], ["1", "5"])

    def test_edit_update_fields_preserves_concurrent_archive(self):
        from django.utils import timezone

        task = Task.objects.create(
            household=self.household,
            name="Archive race",
            target_rhythm=Task.TargetRhythm.WEEKLY,
            target_weekdays="1",
        )
        form = TaskForm(
            self.base_data(
                name="Archive race updated",
                target_rhythm=Task.TargetRhythm.MONTHLY,
                rhythm_month_day="15",
            ),
            instance=task,
            household=self.household,
        )
        self.assertTrue(form.is_valid(), form.errors)
        archived_at = timezone.now()
        Task.objects.filter(pk=task.pk).update(archived_at=archived_at)
        form.save()
        task.refresh_from_db()
        self.assertEqual(task.archived_at, archived_at)
        self.assertEqual(task.name, "Archive race updated")
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.MONTHLY)
        self.assertEqual(task.target_month_day, 15)
        self.assertEqual(task.target_weekdays, "")

    def test_legacy_post_invalid_interval_rejected_on_create_and_edit(self):
        for invalid in ("0", "-3", "abc"):
            with self.subTest(invalid=invalid):
                create = TaskForm(
                    {
                        "name": f"Legacy invalid {invalid}",
                        "target_interval_days": invalid,
                    },
                    household=self.household,
                )
                self.assertFalse(create.is_valid())
                self.assertIn("target_interval_days", create.errors)
                self.assertFalse(
                    Task.objects.filter(name=f"Legacy invalid {invalid}").exists()
                )

                existing = Task.objects.create(
                    household=self.household,
                    name=f"Existing {invalid}",
                    target_interval_days=5,
                )
                edit = TaskForm(
                    {
                        "name": f"Existing {invalid} renamed",
                        "target_interval_days": invalid,
                    },
                    instance=existing,
                    household=self.household,
                )
                self.assertFalse(edit.is_valid())
                self.assertIn("target_interval_days", edit.errors)
                existing.refresh_from_db()
                self.assertEqual(existing.name, f"Existing {invalid}")
                self.assertEqual(existing.target_rhythm, Task.TargetRhythm.EVERY_N_DAYS)
                self.assertEqual(existing.target_interval_days, 5)

    def test_legacy_post_inference_for_interval_and_omitted_fields(self):
        explicit = TaskForm(
            {"name": "Legacy explicit", "target_interval_days": "7"},
            household=self.household,
        )
        self.assertTrue(explicit.is_valid(), explicit.errors)
        task = explicit.save()
        task.refresh_from_db()
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.EVERY_N_DAYS)
        self.assertEqual(task.target_interval_days, 7)

        blank = TaskForm(
            {"name": "Legacy blank", "target_interval_days": ""},
            household=self.household,
        )
        self.assertTrue(blank.is_valid(), blank.errors)
        task = blank.save()
        task.refresh_from_db()
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.NONE)

        edit = TaskForm(
            {"name": "Legacy edit renamed"},
            instance=task,
            household=self.household,
        )
        self.assertTrue(edit.is_valid(), edit.errors)
        task = edit.save()
        task.refresh_from_db()
        self.assertEqual(task.name, "Legacy edit renamed")
        self.assertEqual(task.target_rhythm, Task.TargetRhythm.NONE)


class TaskTargetRhythmMigrationTests(TransactionTestCase):
    migrate_from = ("households", "0008_completion_next_date_and_more")
    migrate_to = ("households", "0009_task_target_rhythm")

    def test_migration_0009_forward_and_reverse_preserve_tasks(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor

        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        old_apps = executor.loader.project_state([self.migrate_from]).apps
        OldHousehold = old_apps.get_model("households", "Household")
        OldTask = old_apps.get_model("households", "Task")
        household = OldHousehold.objects.create()
        interval_seven = OldTask.objects.create(
            household=household,
            name="Interval 7",
            target_interval_days=7,
        )
        interval_one = OldTask.objects.create(
            household=household,
            name="Interval 1",
            target_interval_days=1,
        )
        no_target = OldTask.objects.create(
            household=household,
            name="No target",
            target_interval_days=None,
        )
        next_date = OldTask.objects.create(
            household=household,
            name="Next date",
            scheduling_mode="next_date",
        )

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate([self.migrate_to])
        new_apps = executor.loader.project_state([self.migrate_to]).apps
        NewTask = new_apps.get_model("households", "Task")
        seven = NewTask.objects.get(pk=interval_seven.pk)
        self.assertEqual(seven.target_rhythm, "every_n_days")
        self.assertEqual(seven.target_interval_days, 7)
        one = NewTask.objects.get(pk=interval_one.pk)
        self.assertEqual(one.target_rhythm, "every_n_days")
        self.assertEqual(one.target_interval_days, 1)
        none = NewTask.objects.get(pk=no_target.pk)
        self.assertEqual(none.target_rhythm, "none")
        self.assertIsNone(none.target_interval_days)
        scheduled = NewTask.objects.get(pk=next_date.pk)
        self.assertEqual(scheduled.target_rhythm, "none")
        self.assertIsNone(scheduled.target_interval_days)

        NewTask.objects.filter(pk=seven.pk).update(
            target_rhythm="daily", target_interval_days=None
        )
        NewTask.objects.filter(pk=none.pk).update(
            target_rhythm="weekly", target_weekdays="1,3"
        )
        NewTask.objects.filter(pk=one.pk).update(
            target_rhythm="monthly",
            target_interval_days=None,
            target_month_day=15,
        )
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([self.migrate_from])
            reverted_apps = executor.loader.project_state(
                [self.migrate_from]
            ).apps
            RevertedTask = reverted_apps.get_model("households", "Task")
            daily_as_one = RevertedTask.objects.get(pk=interval_seven.pk)
            self.assertEqual(daily_as_one.target_interval_days, 1)
            weekly_reverted = RevertedTask.objects.get(pk=no_target.pk)
            self.assertIsNone(weekly_reverted.target_interval_days)
            monthly_reverted = RevertedTask.objects.get(pk=interval_one.pk)
            self.assertIsNone(monthly_reverted.target_interval_days)
            scheduled_reverted = RevertedTask.objects.get(pk=next_date.pk)
            self.assertIsNone(scheduled_reverted.target_interval_days)
        finally:
            executor = MigrationExecutor(connection)
            executor.loader.build_graph()
            executor.migrate([self.migrate_to])
