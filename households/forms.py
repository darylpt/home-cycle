from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import transaction
from django.forms.models import InlineForeignKeyField, construct_instance
from django.utils import timezone

from .models import (
    COMPLETION_NOTE_MAX_LENGTH,
    Completion,
    Task,
    TaskCategory,
    normalize_completion_note,
)


class AccessibleFormMixin:
    """Keep widget accessibility attributes in sync with server-side errors."""

    def _sync_accessibility_attrs(self):
        for name, field in self.fields.items():
            widget = field.widget
            if isinstance(widget, forms.RadioSelect):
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
    paired_validation_fields = ("scheduling_mode", "target_interval_days")

    scheduling_mode = forms.ChoiceField(
        label="Scheduling mode",
        choices=Task.SchedulingMode.choices,
        initial=Task.SchedulingMode.INTERVAL,
        required=False,
        widget=AccessibleRadioSelect,
        help_text=(
            "Choose whether HomeCycle estimates a suggested date from a target interval "
            "or lets you record an explicit next date after each completion."
        ),
    )
    target_interval_days = forms.IntegerField(
        label="Target interval in days",
        required=False,
        min_value=1,
        help_text=(
            "Optional for interval scheduling. Leave blank to track elapsed time only; "
            "switching to next-date scheduling clears any saved target interval."
        ),
        widget=forms.NumberInput(
            attrs={"min": 1, "step": 1, "inputmode": "numeric"}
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
        fields = ("name", "scheduling_mode", "target_interval_days")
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
            cleaned_data["target_interval_days"] = None
            self._errors.pop("target_interval_days", None)
        return cleaned_data

    def save(self, commit=True):
        task = super().save(commit=False)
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
                    "target_interval_days",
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
