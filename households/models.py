from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import IntegrityError, models, transaction
from django.db.models import F, Q


COMPLETION_NOTE_MAX_LENGTH = 2000
COMPLETION_NOTE_PREVIEW_LENGTH = 80


def normalize_completion_note(value):
    return (
        (value or "")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .strip()
    )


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

    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="tasks")
    name = models.CharField(max_length=120)
    scheduling_mode = models.CharField(
        max_length=16,
        choices=SchedulingMode.choices,
        default=SchedulingMode.INTERVAL,
    )
    target_interval_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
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
        ]

    @property
    def uses_next_date_scheduling(self):
        return self.scheduling_mode == self.SchedulingMode.NEXT_DATE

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
        if self.uses_next_date_scheduling and self.target_interval_days is not None:
            raise ValidationError(
                {
                    "target_interval_days": (
                        "Target interval only applies when suggesting from a target interval."
                    )
                }
            )

    def save(self, *args, **kwargs):
        self.clean()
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
