from datetime import datetime
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django import forms
from django.utils import timezone
from .models import Auction, Category, Team, PlayerProfile


class StyledFormMixin:
    def apply_styles(self):
        for field in self.fields.values():
            existing = field.widget.attrs.get("class", "")
            field.widget.attrs["class"] = (existing + " form-control").strip()
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = "form-check-input"


class AuctionCreateForm(StyledFormMixin, forms.Form):
    name = forms.CharField(max_length=140, label="Auction name", widget=forms.TextInput(attrs={"placeholder": "e.g. Society Premier League 2027"}))
    league_name = forms.CharField(max_length=140, label="League / society", widget=forms.TextInput(attrs={"placeholder": "Bhayandar Community Sports Club"}))
    venue = forms.CharField(max_length=180, required=False, widget=forms.TextInput(attrs={"placeholder": "Venue or society clubhouse"}))
    scheduled_at = forms.DateTimeField(label="Auction date and time", input_formats=["%Y-%m-%dT%H:%M"], widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"))
    time_zone = forms.CharField(max_length=64, initial="Asia/Kolkata", label="Time zone", widget=forms.TextInput(attrs={"placeholder": "Asia/Kolkata"}))
    initial_purse = forms.IntegerField(min_value=1, label="Purse per team (₹)", initial=10000, widget=forms.NumberInput(attrs={"min": 1, "step": 1}))
    default_base_price = forms.IntegerField(min_value=1, label="Default base price (₹)", initial=100, widget=forms.NumberInput(attrs={"min": 1, "step": 1}))
    default_squad_limit = forms.IntegerField(min_value=1, max_value=50, label="Squad limit per team", initial=11, widget=forms.NumberInput(attrs={"min": 1, "max": 50, "step": 1}))
    team_names = forms.CharField(required=False, label="Team names (one per line)", widget=forms.Textarea(attrs={"rows": 4, "placeholder": "Falcons\nStrikers\nTitans\n..."}), help_text="Optional during draft setup. Add at least two teams before marking the auction Ready.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.apply_styles()

    def clean_time_zone(self):
        value = self.cleaned_data["time_zone"].strip()
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError:
            raise forms.ValidationError("Enter a valid IANA time zone, such as Asia/Kolkata.")
        return value

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("default_base_price") and cleaned.get("initial_purse") and cleaned["default_base_price"] > cleaned["initial_purse"]:
            self.add_error("default_base_price", "Base price cannot be greater than the team purse.")
        if cleaned.get("scheduled_at") and cleaned.get("time_zone"):
            # datetime-local is interpreted in the auction's selected zone, not the server's zone.
            naive = timezone.make_naive(cleaned["scheduled_at"], timezone.get_default_timezone()) if timezone.is_aware(cleaned["scheduled_at"]) else cleaned["scheduled_at"]
            cleaned["scheduled_at"] = timezone.make_aware(naive, ZoneInfo(cleaned["time_zone"]))
        return cleaned


class AuctionEditForm(forms.ModelForm, StyledFormMixin):
    class Meta:
        model = Auction
        fields = ["name", "league_name", "venue", "scheduled_at", "time_zone", "initial_purse", "default_base_price", "default_squad_limit"]
        widgets = {
            "scheduled_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "initial_purse": forms.NumberInput(attrs={"min": 1, "step": 1}),
            "default_base_price": forms.NumberInput(attrs={"min": 1, "step": 1}),
            "default_squad_limit": forms.NumberInput(attrs={"min": 1, "max": 50}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.scheduled_at:
            self.initial["scheduled_at"] = timezone.localtime(self.instance.scheduled_at, ZoneInfo(self.instance.time_zone)).strftime("%Y-%m-%dT%H:%M")
        self.apply_styles()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("default_base_price") and cleaned.get("initial_purse") and cleaned["default_base_price"] > cleaned["initial_purse"]:
            self.add_error("default_base_price", "Base price cannot be greater than the team purse.")
        tz_name = cleaned.get("time_zone")
        if tz_name:
            try:
                zone = ZoneInfo(tz_name)
            except ZoneInfoNotFoundError:
                self.add_error("time_zone", "Enter a valid IANA time zone, such as Asia/Kolkata.")
            else:
                dt = cleaned.get("scheduled_at")
                if dt:
                    naive = timezone.make_naive(dt, timezone.get_default_timezone()) if timezone.is_aware(dt) else dt
                    cleaned["scheduled_at"] = timezone.make_aware(naive, zone)
        return cleaned


class TeamForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Team
        fields = ["name", "captain_name", "captain_mobile", "is_active"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Team name"}),
            "captain_name": forms.TextInput(attrs={"placeholder": "Optional"}),
            "captain_mobile": forms.TextInput(attrs={"placeholder": "Optional"}),
            "is_active": forms.CheckboxInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.apply_styles()


class TeamPurseAdjustmentForm(StyledFormMixin, forms.Form):
    remaining_purse = forms.IntegerField(
        min_value=0,
        label="New remaining purse (₹)",
        widget=forms.NumberInput(attrs={"min": 0, "step": 1}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.apply_styles()


class CategoryForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name", "description", "color", "display_order", "bid_increment", "is_active"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "e.g. Category A"}),
            "description": forms.TextInput(attrs={"placeholder": "Optional category note"}),
            "color": forms.TextInput(attrs={"type": "color"}),
            "display_order": forms.NumberInput(attrs={"min": 0}),
            "bid_increment": forms.NumberInput(attrs={"min": 1, "step": 1}),
            "is_active": forms.CheckboxInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.apply_styles()

    def clean_color(self):
        value = self.cleaned_data["color"]
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise forms.ValidationError("Use a six-digit hex color, for example #2563eb.")
        return value.lower()


class PlayerProfileForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = PlayerProfile
        fields = ["full_name", "photo", "age", "society_or_building", "playing_role", "batting_style", "bowling_style", "experience"]
        widgets = {
            "full_name": forms.TextInput(attrs={"placeholder": "Player's full name"}),
            "age": forms.NumberInput(attrs={"min": 10, "max": 100, "placeholder": "Optional"}),
            "society_or_building": forms.TextInput(attrs={"placeholder": "Optional"}),
            "experience": forms.TextInput(attrs={"placeholder": "Short cricket background"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.apply_styles()
