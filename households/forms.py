from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import transaction
from django.forms.models import InlineForeignKeyField, construct_instance
from django.utils import timezone

from .models import (
    COMPLETION_NOTE_MAX_LENGTH,
    ISO_WEEKDAY_CHOICES,
    Completion,
    Task,
    TaskCategory,
    normalize_completion_note,
    normalize_target_weekdays,
)


class AccessibleFormMixin:
    """Keep widget accessibility attributes in sync with server-side errors."""

    def _sync_accessibility_attrs(self):
        for name, field in self.fields.items():
            widget = field.widget
            if isinstance(
                widget, (forms.RadioSelect, forms.CheckboxSelectMultiple)
            ):
                widget.attrs.pop("aria-invalid", None)
                widget.attrs.pop("aria-describedby", None)
                continue
            bound_field = self[name]
            field_id = bound_field.auto_id
            if not field_id:
                field_id = widget.attrs.get("id") or f"id_{self.add_prefix(name)}"
            described_by = []
            if field.help_text:
                described_by.append(f"{field_id}_helptext")
            if name in self.errors:
                described_by.append(f"{field_id}_error")
                widget.attrs["aria-invalid"] = "true"
            else:
                widget.attrs.pop("aria-invalid", None)
            if described_by:
                widget.attrs["aria-describedby"] = " ".join(described_by)
            else:
                widget.attrs.pop("aria-describedby", None)

    def full_clean(self):
        super().full_clean()
        self._sync_accessibility_attrs()

    def add_error(self, field, error):
        super().add_error(field, error)
        if self.fields:
            self._sync_accessibility_attrs()


class AccessibleRadioSelect(forms.RadioSelect):
    """Radio select whose subwidgets rely on the wrapping radiogroup ARIA."""

    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name,
            value,
            label,
            selected,
            index,
            subindex=subindex,
            attrs=attrs,
        )
        option["attrs"].pop("aria-describedby", None)
        option["attrs"].pop("aria-invalid", None)
        return option


class StaleAwareModelFormMixin:
    """Skip model cross-field validation against stale values on invalid edits."""

    paired_validation_fields = ()

    def _apply_form_cleaned_data(self):
        return None

    def _post_clean(self):
        opts = self._meta
        exclude = self._get_validation_exclusions()
        for name, field in self.fields.items():
            if isinstance(field, InlineForeignKeyField):
                exclude.add(name)
        try:
            self.instance = construct_instance(
                self, self.instance, opts.fields, opts.exclude
            )
        except ValidationError as error:
            self._update_errors(error)

        paired_fields = set(self.paired_validation_fields)
        paired_has_errors = bool(paired_fields & set(self._errors))
        if paired_has_errors:
            exclude.update(paired_fields)
        else:
            self._apply_form_cleaned_data()

        errors = {}
        try:
            self.instance.clean_fields(exclude=exclude)
        except ValidationError as error:
            errors = error.update_error_dict(errors)
        if not paired_has_errors:
            try:
                self.instance.clean()
            except ValidationError as error:
                errors = error.update_error_dict(errors)
        constraint_exclude = set(exclude)
        if errors:
            for name in errors:
                if name != NON_FIELD_ERRORS and name not in constraint_exclude:
                    constraint_exclude.add(name)
        try:
            self.instance.validate_constraints(exclude=constraint_exclude)
        except ValidationError as error:
            errors = error.update_error_dict(errors)
        if errors:
            self._update_errors(ValidationError(errors))

        if self._validate_unique:
            self.validate_unique()


class SignUpForm(AccessibleFormMixin, UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password2"].label = "Confirm password"
        for field in self.fields.values():
            field.widget.attrs.pop("autofocus", None)
        self.fields["username"].widget.attrs.update(
            {
                "autocomplete": "username",
                "spellcheck": "false",
                "autocapitalize": "none",
            }
        )


class HomeCycleAuthenticationForm(AccessibleFormMixin, AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.pop("autofocus", None)
        self.fields["username"].widget.attrs.update(
            {
                "autocomplete": "username",
                "spellcheck": "false",
                "autocapitalize": "none",
            }
        )


class TaskForm(AccessibleFormMixin, StaleAwareModelFormMixin, forms.ModelForm):
    paired_validation_fields = (
        "scheduling_mode",
        "target_rhythm",
        "rhythm_weekdays",
        "rhythm_month_day",
        "target_interval_days",
    )

    scheduling_mode = forms.ChoiceField(
        label="Scheduling mode",
        choices=Task.SchedulingMode.choices,
        initial=Task.SchedulingMode.INTERVAL,
        required=False,
        widget=AccessibleRadioSelect,
        help_text=(
            "Choose whether HomeCycle estimates a suggested date from a target rhythm "
            "or lets you record an explicit next date after each completion."
        ),
    )
    target_rhythm = forms.ChoiceField(
        label="Target rhythm",
        choices=[
            (Task.TargetRhythm.DAILY, "Every day"),
            (Task.TargetRhythm.WEEKLY, "Weekly"),
            (Task.TargetRhythm.MONTHLY, "Monthly"),
            (Task.TargetRhythm.EVERY_N_DAYS, "Every N days"),
            (Task.TargetRhythm.NONE, "No target interval"),
        ],
        initial=Task.TargetRhythm.NONE,
        required=False,
        widget=AccessibleRadioSelect,
    )
    rhythm_weekdays = forms.MultipleChoiceField(
        label="Choose weekdays",
        choices=[
            (str(day), full_name) for day, full_name, _short in ISO_WEEKDAY_CHOICES
        ],
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    rhythm_month_day = forms.ChoiceField(
        label="Day of month",
        choices=[("", "Choose a day")]
        + [(str(day), str(day)) for day in range(1, 29)]
        + [("last", "Last day")],
        required=False,
        widget=forms.Select(attrs={"class": "select-compact"}),
    )
    target_interval_days = forms.IntegerField(
        label="Number of days",
        required=False,
        min_value=1,
        error_messages={
            "invalid": "Enter a whole number of days of 1 or more.",
            "min_value": "Enter a whole number of days of 1 or more.",
        },
        widget=forms.NumberInput(
            attrs={
                "min": 1,
                "step": 1,
                "inputmode": "numeric",
                "class": "input-compact",
            }
        ),
    )
    category_label = forms.CharField(
        label="Category",
        required=False,
        max_length=60,
        help_text="Optional. Type a label, or reuse one your household already uses.",
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    subcategory_label = forms.CharField(
        label="Subcategory",
        required=False,
        max_length=60,
        help_text="Optional. Refine the category with a more specific label.",
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )

    class Meta:
        model = Task
        fields = ("name", "scheduling_mode", "target_rhythm", "target_interval_days")
        labels = {"name": "Task name"}

    def __init__(self, *args, household, **kwargs):
        super().__init__(*args, **kwargs)
        self.household = household
        if not self.instance.household_id:
            self.instance.household = household
        self.order_fields(
            (
                "name",
                "scheduling_mode",
                "target_rhythm",
                "rhythm_weekdays",
                "rhythm_month_day",
                "target_interval_days",
                "category_label",
                "subcategory_label",
            )
        )
        self.fields["name"].widget.attrs.update({"autocomplete": "off"})
        self.fields["category_label"].widget.attrs["list"] = "category-suggestions"
        self.fields["subcategory_label"].widget.attrs["list"] = (
            "subcategory-suggestions"
        )
        self.initial.setdefault(
            "target_rhythm",
            self.instance.target_rhythm or Task.TargetRhythm.NONE,
        )
        if self.instance.pk:
            self.initial.setdefault(
                "rhythm_weekdays",
                [str(day) for day in self.instance.target_weekday_list],
            )
            if self.instance.target_month_last_day:
                month_initial = "last"
            elif self.instance.target_month_day:
                month_initial = str(self.instance.target_month_day)
            else:
                month_initial = ""
            self.initial.setdefault("rhythm_month_day", month_initial)
        categories = list(household.task_categories.select_related("parent"))
        self.category_options = self._unique_labels(
            category.label for category in categories if category.parent_id is None
        )
        self.subcategory_options = self._unique_labels(
            category.label for category in categories if category.parent_id is not None
        )
        if self.instance.pk and self.instance.category_id:
            category = self.instance.category
            if category.parent_id:
                self.initial.setdefault("category_label", category.parent.label)
                self.initial.setdefault("subcategory_label", category.label)
            else:
                self.initial.setdefault("category_label", category.label)

    @property
    def weekday_options(self):
        raw = self["rhythm_weekdays"].value() or []
        if isinstance(raw, str):
            raw = [raw]
        selected = {str(value) for value in raw}
        return [
            (str(day), full_name, short_name, str(day) in selected)
            for day, full_name, short_name in ISO_WEEKDAY_CHOICES
        ]

    @staticmethod
    def _unique_labels(labels):
        seen = set()
        result = []
        for label in sorted(labels, key=lambda value: (value.casefold(), value)):
            key = label.casefold()
            if key not in seen:
                seen.add(key)
                result.append(label)
        return result

    def clean_scheduling_mode(self):
        mode = self.cleaned_data.get("scheduling_mode")
        if not mode:
            return (
                self.instance.scheduling_mode
                if self.instance.pk
                else Task.SchedulingMode.INTERVAL
            )
        return mode

    def clean(self):
        cleaned_data = super().clean()
        if (
            "category_label" in cleaned_data
            and not cleaned_data["category_label"]
            and cleaned_data.get("subcategory_label")
        ):
            self.add_error(
                "subcategory_label",
                "Choose a category before adding a subcategory.",
            )
        if cleaned_data.get("scheduling_mode") == Task.SchedulingMode.NEXT_DATE:
            cleaned_data["target_rhythm"] = Task.TargetRhythm.NONE
            cleaned_data["target_interval_days"] = None
            cleaned_data["rhythm_weekdays"] = []
            cleaned_data["rhythm_month_day"] = ""
            for field_name in (
                "target_rhythm",
                "rhythm_weekdays",
                "rhythm_month_day",
                "target_interval_days",
            ):
                self._errors.pop(field_name, None)
            return cleaned_data

        if cleaned_data.get("scheduling_mode") != Task.SchedulingMode.INTERVAL:
            return cleaned_data

        if "target_rhythm" in self.data:
            rhythm = cleaned_data.get("target_rhythm")
            if not rhythm:
                if "target_rhythm" not in self.errors:
                    self.add_error("target_rhythm", "Choose a target rhythm.")
                rhythm = None
            elif rhythm:
                cleaned_data["target_rhythm"] = rhythm
        else:
            if self.is_bound and "target_interval_days" in self.data:
                raw_value = self.data.get("target_interval_days")
                if isinstance(raw_value, (list, tuple)):
                    raw_value = raw_value[-1] if raw_value else ""
                raw_interval = (
                    "" if raw_value is None else str(raw_value)
                ).strip()
                if (
                    cleaned_data.get("target_interval_days") is not None
                    or "target_interval_days" in self.errors
                    or raw_interval != ""
                ):
                    rhythm = Task.TargetRhythm.EVERY_N_DAYS
                else:
                    rhythm = Task.TargetRhythm.NONE
            elif not self.is_bound:
                rhythm = (
                    self.initial.get("target_rhythm")
                    or self.instance.target_rhythm
                    or Task.TargetRhythm.NONE
                )
            else:
                rhythm = (
                    self.instance.target_rhythm
                    if self.instance.pk
                    else Task.TargetRhythm.NONE
                )
            cleaned_data["target_rhythm"] = rhythm
            if (
                self.is_bound
                and "target_rhythm" not in self.data
                and self.instance.pk
            ):
                if (
                    rhythm == Task.TargetRhythm.EVERY_N_DAYS
                    and "target_interval_days" not in self.data
                    and cleaned_data.get("target_interval_days") is None
                    and self.instance.target_interval_days is not None
                ):
                    cleaned_data["target_interval_days"] = (
                        self.instance.target_interval_days
                    )
                if (
                    rhythm == Task.TargetRhythm.WEEKLY
                    and "rhythm_weekdays" not in self.data
                    and not cleaned_data.get("rhythm_weekdays")
                ):
                    cleaned_data["rhythm_weekdays"] = [
                        str(day)
                        for day in self.instance.target_weekday_list
                    ]
                if (
                    rhythm == Task.TargetRhythm.MONTHLY
                    and "rhythm_month_day" not in self.data
                    and not cleaned_data.get("rhythm_month_day")
                ):
                    if self.instance.target_month_last_day:
                        cleaned_data["rhythm_month_day"] = "last"
                    elif self.instance.target_month_day:
                        cleaned_data["rhythm_month_day"] = str(
                            self.instance.target_month_day
                        )

        if rhythm != Task.TargetRhythm.WEEKLY:
            cleaned_data["rhythm_weekdays"] = []
            self._errors.pop("rhythm_weekdays", None)
        if rhythm != Task.TargetRhythm.MONTHLY:
            cleaned_data["rhythm_month_day"] = ""
            self._errors.pop("rhythm_month_day", None)
        if rhythm != Task.TargetRhythm.EVERY_N_DAYS:
            cleaned_data["target_interval_days"] = None
            self._errors.pop("target_interval_days", None)

        if rhythm == Task.TargetRhythm.WEEKLY:
            weekdays = cleaned_data.get("rhythm_weekdays")
            if weekdays is not None:
                if not weekdays:
                    if "rhythm_weekdays" not in self.errors:
                        self.add_error(
                            "rhythm_weekdays",
                            "Choose at least one weekday.",
                        )
                    cleaned_data["rhythm_weekdays"] = []
                else:
                    ordered = sorted({int(value) for value in weekdays})
                    cleaned_data["rhythm_weekdays"] = [
                        str(day) for day in ordered
                    ]
        elif rhythm == Task.TargetRhythm.MONTHLY:
            month_day = cleaned_data.get("rhythm_month_day")
            if month_day is not None and not month_day:
                if "rhythm_month_day" not in self.errors:
                    self.add_error(
                        "rhythm_month_day",
                        "Choose a day of the month or last day.",
                    )
        elif rhythm == Task.TargetRhythm.EVERY_N_DAYS:
            days = cleaned_data.get("target_interval_days")
            if days is None and "target_interval_days" not in self.errors:
                self.add_error(
                    "target_interval_days",
                    "Enter a whole number of days of 1 or more.",
                )
        return cleaned_data

    def _apply_rhythm_to_instance(self, task):
        rhythm = (
            self.cleaned_data.get("target_rhythm")
            or Task.TargetRhythm.NONE
        )
        task.target_rhythm = rhythm
        if rhythm == Task.TargetRhythm.EVERY_N_DAYS:
            task.target_interval_days = self.cleaned_data.get(
                "target_interval_days"
            )
        else:
            task.target_interval_days = None
        if rhythm == Task.TargetRhythm.WEEKLY:
            task.target_weekdays = normalize_target_weekdays(
                self.cleaned_data.get("rhythm_weekdays") or []
            )
        else:
            task.target_weekdays = ""
        if rhythm == Task.TargetRhythm.MONTHLY:
            value = self.cleaned_data.get("rhythm_month_day") or ""
            if value == "last":
                task.target_month_day = None
                task.target_month_last_day = True
            else:
                task.target_month_day = int(value) if value else None
                task.target_month_last_day = False
        else:
            task.target_month_day = None
            task.target_month_last_day = False

    def _apply_form_cleaned_data(self):
        if self.cleaned_data:
            self._apply_rhythm_to_instance(self.instance)

    def save(self, commit=True):
        task = super().save(commit=False)
        self._apply_rhythm_to_instance(task)
        if not commit:
            return task
        with transaction.atomic():
            task.category = TaskCategory.resolve(
                self.household,
                self.cleaned_data["category_label"],
                self.cleaned_data["subcategory_label"],
            )
            task.save(
                update_fields=(
                    "name",
                    "scheduling_mode",
                    "target_rhythm",
                    "target_interval_days",
                    "target_weekdays",
                    "target_month_day",
                    "target_month_last_day",
                    "category",
                )
                if not task._state.adding
                else None
            )
            self.save_m2m()
        return task


class CompletionNoteField(forms.CharField):
    def to_python(self, value):
        return normalize_completion_note(super().to_python(value))


class CompletionForm(
    AccessibleFormMixin, StaleAwareModelFormMixin, forms.ModelForm
):
    paired_validation_fields = ("completed_on", "next_date")

    attributed_to = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        label="Recorded by",
        empty_label="No member attributed",
    )
    next_date = forms.DateField(
        label="Next date (optional)",
        required=False,
        help_text=(
            "Optional follow-up or appointment date if you already know it. "
            "Leave blank if it isn't scheduled yet."
        ),
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    note = CompletionNoteField(
        label="Note (optional)",
        required=False,
        max_length=COMPLETION_NOTE_MAX_LENGTH,
        help_text=(
            "Optional context to remember, such as vet instructions or what happened."
        ),
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    class Meta:
        model = Completion
        fields = ("completed_on", "attributed_to", "next_date", "note")
        labels = {"completed_on": "Completion date"}
        widgets = {"completed_on": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, task, household, current_user, **kwargs):
        super().__init__(*args, **kwargs)
        self.task = task
        self.show_next_date = task.uses_next_date_scheduling or bool(
            self.instance.pk and self.instance.next_date is not None
        )
        if not self.show_next_date:
            self.fields.pop("next_date")
        elif not task.uses_next_date_scheduling:
            self.fields["next_date"].help_text = (
                "Previously recorded next date. You can clear or adjust it while this task "
                "uses interval scheduling."
            )
        self.fields["attributed_to"].queryset = User.objects.filter(
            household_membership__household=household
        ).distinct()
        if self.instance.pk and self.instance.attributed_to_id:
            self.fields["attributed_to"].queryset |= User.objects.filter(
                pk=self.instance.attributed_to_id
            ).distinct()
        self.fields["attributed_to"].queryset = self.fields[
            "attributed_to"
        ].queryset.order_by("username")
        self.fields["completed_on"].widget.attrs["max"] = timezone.localdate().isoformat()
        if not self.is_bound:
            self.initial.setdefault("completed_on", timezone.localdate())
            if not self.instance.pk:
                self.initial["attributed_to"] = current_user.pk

    def clean_completed_on(self):
        completed_on = self.cleaned_data["completed_on"]
        if completed_on > timezone.localdate():
            raise ValidationError("Completion date cannot be in the future.")
        return completed_on

    def clean_note(self):
        return normalize_completion_note(self.cleaned_data.get("note"))

    def clean(self):
        cleaned_data = super().clean()
        completed_on = cleaned_data.get("completed_on")
        if completed_on:
            existing = Completion.objects.filter(task=self.task, completed_on=completed_on)
            if self.instance.pk:
                existing = existing.exclude(pk=self.instance.pk)
            if existing.exists():
                self.add_error(
                    "completed_on",
                    "A completion already exists on this date.",
                )
        next_date = cleaned_data.get("next_date")
        if completed_on and next_date and next_date < completed_on:
            self.add_error(
                "next_date",
                "Next date cannot be before the completion date.",
            )
        return cleaned_data
