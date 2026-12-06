from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm

from . import lessons, singer
from .ai import guardrails


class VoxAuthenticationForm(AuthenticationForm):
    """Django's login form with the site's input classes."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


class SignUpForm(UserCreationForm):
    """UserCreationForm (so every password rule still applies) plus an email field."""

    email = forms.EmailField(required=False, help_text="Optional.")

    class Meta(UserCreationForm.Meta):
        fields = ("username", "email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


class TutorForm(forms.Form):
    question = forms.CharField(
        label="Your question",
        max_length=guardrails.MAX_INPUT_CHARS,
        strip=True,
        widget=forms.TextInput(attrs={
            "class": "form-control form-control-lg",
            "placeholder": "e.g. What interval did I sing at the start?",
            "autocomplete": "off",
        }),
    )
    topic = forms.ChoiceField(label="Topic", required=False,
                              choices=[("", "Any topic")] + [(l["slug"], l["title"]) for l in lessons.LESSONS],
                              widget=forms.Select(attrs={"class": "form-select form-select-sm"}))
    score = forms.TypedChoiceField(label="About my recording", required=False,
                                   coerce=int, empty_value=None,
                                   widget=forms.Select(attrs={"class": "form-select form-select-sm"}))

    def __init__(self, *args, scores=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["score"].choices = [("", "None")] + [(s.pk, s.title) for s in scores]


class GoalsForm(forms.Form):
    """What the singer is working towards (Tutor page, "What I know about your voice")."""
    aim = forms.ChoiceField(label="Main goal", required=False, choices=singer.AIMS,
                            widget=forms.Select(attrs={"class": "form-select form-select-sm"}))
    towards = forms.CharField(label="Working towards", required=False, max_length=80, strip=True,
                              widget=forms.TextInput(attrs={"class": "form-control form-control-sm",
                                                            "placeholder": "e.g. Alto part in our spring concert"}))
    date = forms.DateField(label="Date (optional)", required=False,
                           widget=forms.DateInput(attrs={"class": "form-control form-control-sm", "type": "date"}))
    style = forms.ChoiceField(label="Style", required=False, choices=singer.STYLES,
                              widget=forms.Select(attrs={"class": "form-select form-select-sm"}))

    def as_goals(self):
        d = self.cleaned_data
        out = {"aim": d.get("aim") or "", "towards": guardrails.clean_text(d.get("towards") or "", 80),
               "style": d.get("style") or ""}
        if d.get("date"):
            out["date"] = d["date"].isoformat()
        return {k: v for k, v in out.items() if v}


class SettingsForm(forms.Form):
    ai_harmony_enabled = forms.BooleanField(
        label="AI harmony suggestions in the Score editor",
        required=False,
        help_text="Off by default. When on, the AI only suggests parts; you accept or reject each one.",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input", "role": "switch"}),
    )
