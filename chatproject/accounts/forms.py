"""Forms for user registration and login with Bootstrap 5 styling."""
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm

User = get_user_model()


class BootstrapFormMixin:
    """Apply Bootstrap 5 form-control styling to all bound fields."""

    def _apply_bootstrap_classes(self):
        for field in self.fields.values():
            existing = field.widget.attrs.get("class", "")
            field.widget.attrs["class"] = f"{existing} form-control".strip()


class RegisterForm(BootstrapFormMixin, UserCreationForm):
    """Registration form collecting full name, unique username, and optional email."""

    full_name = forms.CharField(
        max_length=150,
        required=True,
        label="Full Name",
        help_text="Shown in chats and your profile.",
    )
    email = forms.EmailField(required=False, help_text="Optional (no verification email sent).")

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("full_name", "username", "email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._apply_bootstrap_classes()
        self.fields["full_name"].widget.attrs.setdefault("placeholder", "e.g. Ashish Sharma")
        self.fields["username"].widget.attrs.setdefault("placeholder", "e.g. ashish_01")

    def clean_full_name(self):
        name = " ".join(self.cleaned_data["full_name"].split())
        if len(name) < 2:
            raise forms.ValidationError("Full name must be at least 2 characters.")
        return name

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("A user with that username already exists.")
        return username

    def save(self, commit=True):
        user = super().save(commit=False)
        parts = self.cleaned_data["full_name"].split(None, 1)
        user.first_name = parts[0]
        user.last_name = parts[1] if len(parts) > 1 else ""
        if commit:
            user.save()
        return user


class LoginForm(BootstrapFormMixin, AuthenticationForm):
    """Standard Django authentication form with Bootstrap 5 styling."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._apply_bootstrap_classes()
