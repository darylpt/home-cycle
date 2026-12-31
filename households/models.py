import calendar
from datetime import date, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import IntegrityError, models, transaction
from django.db.models import F, Q


COMPLETION_NOTE_MAX_LENGTH = 2000
COMPLETION_NOTE_PREVIEW_LENGTH = 80

ISO_WEEKDAY_CHOICES = (
    (1, "Monday", "Mon"),
    (2, "Tuesday", "Tue"),
    (3, "Wednesday", "Wed"),
    (4, "Thursday", "Thu"),
    (5, "Friday", "Fri"),
    (6, "Saturday", "Sat"),
    (7, "Sunday", "Sun"),
)
WEEKDAY_FULL_NAMES = {
    value: full_name for value, full_name, _short_name in ISO_WEEKDAY_CHOICES
}
WEEKDAY_SHORT_NAMES = {
    value: short_name for value, _full_name, short_name in ISO_WEEKDAY_CHOICES
}


def normalize_completion_note(value):
    return (
        (value or "")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .strip()
    )


def normalize_target_weekdays(value):
    if value is None:
        return ""
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return ""
        tokens = value.split(",")
    elif isinstance(value, (bool, int)) or not hasattr(value, "__iter__"):
        raise ValidationError("Choose valid weekdays.")
    else:
        tokens = list(value)
    days = set()
    for token in tokens:
        if isinstance(token, bool):
            raise ValidationError("Choose valid weekdays.")
        if isinstance(token, int):
            day = token
        elif isinstance(token, str):
            token = token.strip()
            if not token or not token.isascii() or not token.isdigit():
                raise ValidationError("Choose valid weekdays.")
            day = int(token)
        else:
            raise ValidationError("Choose valid weekdays.")
        if day < 1 or day > 7:
            raise ValidationError("Choose valid weekdays.")
        days.add(day)
    return ",".join(str(day) for day in sorted(days))


def format_ordinal(value):
    number = int(value)
    if 10 <= number % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def format_day_count(days):
    if days is None:
        return ""
    if isinstance(days, bool):
        raise TypeError("Day count cannot be a boolean.")
    if isinstance(days, int) or days == int(days):
        whole = int(days)
        return f"{whole} {'day' if whole == 1 else 'days'}"
    return f"{days:.1f} days"


def format_target_rhythm(task):
    if task.uses_next_date_scheduling:
        return ""
    rhythm = task.target_rhythm
    if rhythm == Task.TargetRhythm.DAILY:
        return "Every day"
    if rhythm == Task.TargetRhythm.EVERY_N_DAYS:
        days = task.target_interval_days
        if days == 1:
            return "Every day"
        if days:
            return f"Every {format_day_count(days)}"
        return ""
    if rhythm == Task.TargetRhythm.WEEKLY:
        weekdays = task.target_weekday_list
        if not weekdays:
            return ""
        if len(weekdays) == 1:
            return f"Every {WEEKDAY_FULL_NAMES[weekdays[0]]}"
        names = ", ".join(WEEKDAY_SHORT_NAMES[day] for day in weekdays)
        return f"Weekly on {names}"
    if rhythm == Task.TargetRhythm.MONTHLY:
        if task.target_month_last_day:
            return "Monthly on last day"
        day = task.target_month_day
        if day and 1 <= day <= 28:
            return f"Monthly on the {format_ordinal(day)}"
        return ""
    if rhythm == Task.TargetRhythm.NONE:
        return "No target interval"
    return ""


def compute_suggested_date(task, last_completed_on):
    if last_completed_on is None or task.uses_next_date_scheduling:
        return None
    rhythm = task.target_rhythm
    if rhythm == Task.TargetRhythm.NONE:
        return None
    if rhythm == Task.TargetRhythm.DAILY:
        if (date.max - last_completed_on).days < 1:
            return None
        return last_completed_on + timedelta(days=1)
    if rhythm == Task.TargetRhythm.EVERY_N_DAYS:
        days = task.target_interval_days
        if not days or days < 1 or days > (date.max - last_completed_on).days:
            return None
        return last_completed_on + timedelta(days=days)
    if rhythm == Task.TargetRhythm.WEEKLY:
        weekdays = task.target_weekday_list
        if not weekdays:
            return None
        current_weekday = last_completed_on.isoweekday()
        delta = min(
            ((weekday - current_weekday - 1) % 7) + 1 for weekday in weekdays
        )
        if delta > (date.max - last_completed_on).days:
            return None
        return last_completed_on + timedelta(days=delta)
    if rhythm == Task.TargetRhythm.MONTHLY:
        year, month = last_completed_on.year, last_completed_on.month
        if task.target_month_last_day:
            candidate = date(year, month, calendar.monthrange(year, month)[1])
            if candidate > last_completed_on:
                return candidate
            if month == 12:
                if year >= 9999:
                    return None
                next_year, next_month = year + 1, 1
            else:
                next_year, next_month = year, month + 1
            last_day = calendar.monthrange(next_year, next_month)[1]
            return date(next_year, next_month, last_day)
        day = task.target_month_day
        if not day or not (1 <= day <= 28):
            return None
        candidate = date(year, month, day)
        if candidate > last_completed_on:
            return candidate
        if month == 12:
            if year >= 9999:
                return None
            return date(year + 1, 1, day)
        return date(year, month + 1, day)
    return None


class Household(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)


class Membership(models.Model):
    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="members")
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="household_membership",
    )
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("joined_at", "pk")


class TaskCategory(models.Model):
    household = models.ForeignKey(
        Household,
        on_delete=models.CASCADE,
        related_name="task_categories",
    )
    label = models.CharField(max_length=60)
    folded_label = models.CharField(max_length=180, editable=False)
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="children",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("label", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("household", "folded_label"),
                condition=Q(parent__isnull=True),
                name="unique_task_category_folded_label_per_household",
            ),
            models.UniqueConstraint(
                fields=("parent", "folded_label"),
                condition=Q(parent__isnull=False),
                name="unique_task_subcategory_folded_label_per_parent",
            ),
        ]

    def __str__(self):
        return self.label

    @property
    def display_label(self):
        if self.parent_id:
            return f"{self.parent.label} / {self.label}"
        return self.label

    def clean(self):
        self.folded_label = (self.label or "").casefold()
        if self.parent_id is not None:
            if self.parent.household_id != self.household_id:
                raise ValidationError(
                    {"parent": "Subcategories must belong to the same household."}
                )
            if self.parent.parent_id is not None:
                raise ValidationError(
                    {"parent": "Categories support only one level of subcategories."}
                )
        siblings = type(self).objects.filter(
            household=self.household,
            parent=self.parent,
            folded_label=self.folded_label,
        )
        if self.pk:
            siblings = siblings.exclude(pk=self.pk)
        if siblings.exists():
            raise ValidationError(
                {"label": "A category with this label already exists."}
            )
        if not self.pk:
            return
        previous_household_id = (
            type(self)
            .objects.filter(pk=self.pk)
            .values_list("household_id", flat=True)
            .first()
        )
        if (
            previous_household_id is not None
            and previous_household_id != self.household_id
            and (self.tasks.exists() or self.children.exists())
        ):
            raise ValidationError(
                {"household": "Categories in use cannot change household."}
            )
        if self.parent_id is not None and self.children.exists():
            raise ValidationError(
                {"parent": "Categories with subcategories cannot become subcategories."}
            )

    def save(self, *args, **kwargs):
        self.folded_label = (self.label or "").casefold()
        self.clean()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if "label" in update_fields:
                update_fields.add("folded_label")
                kwargs["update_fields"] = update_fields
        return super().save(*args, **kwargs)

    @classmethod
    def resolve(cls, household, category_label, subcategory_label):
        category_label = (category_label or "").strip()
        subcategory_label = (subcategory_label or "").strip()
        if not category_label:
            if subcategory_label:
                raise ValidationError(
                    {"subcategory": "Choose a category before adding a subcategory."}
                )
            return None
        category = cls._label_node(household, category_label, parent=None)
        if not subcategory_label:
            return category
        return cls._label_node(household, subcategory_label, parent=category)

    @classmethod
    def _label_node(cls, household, label, parent):
        target_label = label.casefold()

        def find_existing():
            return (
                cls.objects.filter(
                    household=household,
                    parent=parent,
                    folded_label=target_label,
                )
                .order_by("label", "pk")
                .first()
            )

        try:
            with transaction.atomic():
                existing = find_existing()
                if existing is not None:
                    return existing
                return cls.objects.create(
                    household=household,
                    parent=parent,
                    label=label,
                )
        except (IntegrityError, ValidationError):
            existing = find_existing()
            if existing is not None:
                return existing
            raise


class Task(models.Model):
    class SchedulingMode(models.TextChoices):
        INTERVAL = "interval", "Suggest from target interval"
        NEXT_DATE = "next_date", "Set next date after each completion"

    class TargetRhythm(models.TextChoices):
        NONE = "none", "No target interval"
        DAILY = "daily", "Every day"
        WEEKLY = "weekly", "Weekly"
        MONTHLY = "monthly", "Monthly"
        EVERY_N_DAYS = "every_n_days", "Every N days"

    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="tasks")
    name = models.CharField(max_length=120)
    scheduling_mode = models.CharField(
        max_length=16,
        choices=SchedulingMode.choices,
        default=SchedulingMode.INTERVAL,
    )
    target_rhythm = models.CharField(
        max_length=16,
        choices=TargetRhythm.choices,
        default=TargetRhythm.NONE,
    )
    target_interval_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    target_weekdays = models.CharField(max_length=13, blank=True, default="")
    target_month_day = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(28)],
    )
    target_month_last_day = models.BooleanField(default=False)
    category = models.ForeignKey(
        TaskCategory,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tasks",
    )
    archived_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("name", "pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(target_interval_days__isnull=True) | Q(target_interval_days__gte=1),
                name="task_interval_positive_or_null",
            ),
            models.CheckConstraint(
                condition=Q(scheduling_mode__in=("interval", "next_date")),
                name="task_scheduling_mode_valid",
            ),
            models.CheckConstraint(
                condition=Q(scheduling_mode="interval") | Q(target_interval_days__isnull=True),
                name="task_next_date_mode_without_target_interval",
            ),
            models.CheckConstraint(
                condition=Q(target_rhythm__in=("none", "daily", "weekly", "monthly", "every_n_days")),
                name="task_target_rhythm_valid",
            ),
            models.CheckConstraint(
                condition=Q(scheduling_mode="interval")
                | (
                    Q(target_rhythm="none")
                    & Q(target_weekdays="")
                    & Q(target_month_day__isnull=True)
                    & Q(target_month_last_day=False)
                ),
                name="task_next_date_mode_without_target_rhythm",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        target_rhythm="none",
                        target_interval_days__isnull=True,
                        target_weekdays="",
                        target_month_day__isnull=True,
                        target_month_last_day=False,
                    )
                    | Q(
                        target_rhythm="daily",
                        target_interval_days__isnull=True,
                        target_weekdays="",
                        target_month_day__isnull=True,
                        target_month_last_day=False,
                    )
                    | (
                        Q(
                            target_rhythm="weekly",
                            target_interval_days__isnull=True,
                            target_month_day__isnull=True,
                            target_month_last_day=False,
                        )
                        & ~Q(target_weekdays="")
                    )
                    | (
                        Q(
                            target_rhythm="monthly",
                            target_interval_days__isnull=True,
                            target_weekdays="",
                        )
                        & (
                            Q(
                                target_month_day__isnull=False,
                                target_month_day__gte=1,
                                target_month_day__lte=28,
                                target_month_last_day=False,
                            )
                            | Q(target_month_day__isnull=True, target_month_last_day=True)
                        )
                    )
                    | Q(
                        target_rhythm="every_n_days",
                        target_interval_days__isnull=False,
                        target_interval_days__gte=1,
                        target_weekdays="",
                        target_month_day__isnull=True,
                        target_month_last_day=False,
                    )
                ),
                name="task_target_rhythm_fields_consistent",
            ),
        ]

    @property
    def uses_next_date_scheduling(self):
        return self.scheduling_mode == self.SchedulingMode.NEXT_DATE

    @property
    def target_weekday_list(self):
        if not self.target_weekdays:
            return []
        try:
            normalized = normalize_target_weekdays(self.target_weekdays)
        except ValidationError:
            return []
        if not normalized:
            return []
        return [int(value) for value in normalized.split(",")]

    @property
    def has_target_rhythm(self):
        return (
            not self.uses_next_date_scheduling
            and self.target_rhythm != self.TargetRhythm.NONE
        )

    @property
    def fixed_target_interval_days(self):
        if self.uses_next_date_scheduling:
            return None
        if self.target_rhythm == self.TargetRhythm.DAILY:
            return 1
        if self.target_rhythm == self.TargetRhythm.EVERY_N_DAYS:
            return self.target_interval_days
        return None

    def clean(self):
        if self.category_id and self.household_id:
            if self.category.household_id != self.household_id:
                raise ValidationError(
                    {"category": "Task and category must share a household."}
                )
        if self.scheduling_mode not in self.SchedulingMode.values:
            raise ValidationError(
                {"scheduling_mode": "Choose a valid scheduling mode."}
            )
        if self.uses_next_date_scheduling:
            errors = {}
            if self.target_interval_days is not None:
                errors["target_interval_days"] = (
                    "Target interval only applies when suggesting from a target interval."
                )
            if (
                self.target_rhythm != self.TargetRhythm.NONE
                or (self.target_weekdays or "")
                or self.target_month_day is not None
                or self.target_month_last_day
            ):
                errors["target_rhythm"] = (
                    "Target rhythm only applies when suggesting from a target rhythm."
                )
            if errors:
                raise ValidationError(errors)
            self.target_rhythm = self.TargetRhythm.NONE
            self.target_weekdays = ""
            self.target_month_day = None
            self.target_month_last_day = False
            return

        if self.target_rhythm not in self.TargetRhythm.values:
            raise ValidationError(
                {"target_rhythm": "Choose a valid target rhythm."}
            )
        if (
            self.target_rhythm == self.TargetRhythm.NONE
            and self.target_interval_days is not None
            and not (self.target_weekdays or "")
            and self.target_month_day is None
            and not self.target_month_last_day
        ):
            self.target_rhythm = self.TargetRhythm.EVERY_N_DAYS
        if self.target_weekdays:
            try:
                self.target_weekdays = normalize_target_weekdays(
                    self.target_weekdays
                )
            except ValidationError as error:
                raise ValidationError({"target_weekdays": error.messages})
        else:
            self.target_weekdays = ""

        errors = {}
        rhythm = self.target_rhythm
        if rhythm == self.TargetRhythm.NONE:
            if self.target_interval_days is not None:
                errors["target_interval_days"] = (
                    "Target interval only applies to the Every N days rhythm."
                )
            if self.target_weekdays:
                errors["target_weekdays"] = (
                    "Weekdays only apply to the Weekly rhythm."
                )
            if self.target_month_day is not None or self.target_month_last_day:
                errors["target_month_day"] = (
                    "Day of month only applies to the Monthly rhythm."
                )
        elif rhythm == self.TargetRhythm.DAILY:
            if self.target_interval_days is not None:
                errors["target_interval_days"] = (
                    "Target interval only applies to the Every N days rhythm."
                )
            if self.target_weekdays:
                errors["target_weekdays"] = (
                    "Weekdays only apply to the Weekly rhythm."
                )
            if self.target_month_day is not None or self.target_month_last_day:
                errors["target_month_day"] = (
                    "Day of month only applies to the Monthly rhythm."
                )
        elif rhythm == self.TargetRhythm.EVERY_N_DAYS:
            if self.target_interval_days is None or self.target_interval_days < 1:
                errors["target_interval_days"] = (
                    "Enter a whole number of days of 1 or more."
                )
            if self.target_weekdays:
                errors["target_weekdays"] = (
                    "Weekdays only apply to the Weekly rhythm."
                )
            if self.target_month_day is not None or self.target_month_last_day:
                errors["target_month_day"] = (
                    "Day of month only applies to the Monthly rhythm."
                )
        elif rhythm == self.TargetRhythm.WEEKLY:
            if not self.target_weekdays:
                errors["target_weekdays"] = "Choose at least one weekday."
            if self.target_interval_days is not None:
                errors["target_interval_days"] = (
                    "Target interval only applies to the Every N days rhythm."
                )
            if self.target_month_day is not None or self.target_month_last_day:
                errors["target_month_day"] = (
                    "Day of month only applies to the Monthly rhythm."
                )
        elif rhythm == self.TargetRhythm.MONTHLY:
            if self.target_interval_days is not None:
                errors["target_interval_days"] = (
                    "Target interval only applies to the Every N days rhythm."
                )
            if self.target_weekdays:
                errors["target_weekdays"] = (
                    "Weekdays only apply to the Weekly rhythm."
                )
            if self.target_month_last_day:
                if self.target_month_day is not None:
                    errors["target_month_day"] = (
                        "Choose either a day of the month or last day."
                    )
            elif self.target_month_day is None or not (
                1 <= self.target_month_day <= 28
            ):
                errors["target_month_day"] = (
                    "Choose a day of the month or last day."
                )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        previous_rhythm = self.target_rhythm
        previous_weekdays = self.target_weekdays
        self.clean()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if self.target_rhythm != previous_rhythm:
                update_fields.add("target_rhythm")
            if self.target_weekdays != previous_weekdays:
                update_fields.add("target_weekdays")
            kwargs["update_fields"] = update_fields
        return super().save(*args, **kwargs)


class Completion(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="completions")
    completed_on = models.DateField()
    attributed_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attributed_completions",
    )
    next_date = models.DateField(null=True, blank=True)
    note = models.TextField(
        blank=True,
        default="",
        max_length=COMPLETION_NOTE_MAX_LENGTH,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-completed_on", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("task", "completed_on"),
                name="one_completion_per_task_date",
            ),
            models.CheckConstraint(
                condition=Q(next_date__isnull=True) | Q(next_date__gte=F("completed_on")),
                name="completion_next_date_not_before_completed_on",
            ),
        ]

    def clean(self):
        self.note = normalize_completion_note(self.note)
        if len(self.note) > COMPLETION_NOTE_MAX_LENGTH:
            raise ValidationError(
                {
                    "note": f"Ensure this value has at most "
                    f"{COMPLETION_NOTE_MAX_LENGTH} characters."
                }
            )
        if self.next_date is not None and self.completed_on is not None:
            if self.next_date < self.completed_on:
                raise ValidationError(
                    {"next_date": "Next date cannot be before the completion date."}
                )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)


class CompletionRevision(models.Model):
    completion = models.ForeignKey(
        Completion,
        on_delete=models.CASCADE,
        related_name="revisions",
    )
    previous_completed_on = models.DateField()
    previous_attributed_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    new_completed_on = models.DateField()
    new_attributed_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    previous_note = models.TextField(
        blank=True,
        default="",
        max_length=COMPLETION_NOTE_MAX_LENGTH,
    )
    new_note = models.TextField(
        blank=True,
        default="",
        max_length=COMPLETION_NOTE_MAX_LENGTH,
    )
    previous_next_date = models.DateField(null=True, blank=True)
    new_next_date = models.DateField(null=True, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    undone_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-pk")

    @property
    def note_changed(self):
        return self.previous_note != self.new_note

    @property
    def next_date_changed(self):
        return self.previous_next_date != self.new_next_date

    @property
    def has_long_note_change(self):
        return any(
            len(note) > COMPLETION_NOTE_PREVIEW_LENGTH
            or "\n" in note
            or "\r" in note
            for note in (self.previous_note, self.new_note)
        )


class Invitation(models.Model):
    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="invitations")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_household_invitations",
    )
    token_digest = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-pk")
