import secrets
import uuid
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator, RegexValidator
from django.db import models
from django.utils import timezone


def new_display_token():
    return secrets.token_urlsafe(32)


def validate_image_size(upload):
    if upload.size > 5 * 1024 * 1024:
        from django.core.exceptions import ValidationError
        raise ValidationError("Image must be 5 MB or smaller.")


class Auction(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        REGISTRATION_OPEN = "registration_open", "Registration open"
        READY = "ready", "Ready"
        LIVE = "live", "Live"
        PAUSED = "paused", "Paused"
        COMPLETED = "completed", "Completed"
        ARCHIVED = "archived", "Archived"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=140)
    league_name = models.CharField(max_length=140)
    venue = models.CharField(max_length=180, blank=True)
    scheduled_at = models.DateTimeField()
    time_zone = models.CharField(max_length=64, default="Asia/Kolkata")
    initial_purse = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    default_base_price = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    bid_increment = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    default_squad_limit = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(50)])
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT, db_index=True)
    display_token = models.CharField(max_length=64, unique=True, default=new_display_token, editable=False)
    registration_opens_at = models.DateTimeField(null=True, blank=True)
    registration_closes_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="created_auctions")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-scheduled_at", "name"]

    def __str__(self):
        return self.name


class Team(models.Model):
    auction = models.ForeignKey(Auction, on_delete=models.CASCADE, related_name="teams")
    name = models.CharField(max_length=100)
    captain_name = models.CharField(max_length=100, blank=True)
    captain_mobile = models.CharField(max_length=20, blank=True)
    logo = models.ImageField(upload_to="team-logos/", blank=True, validators=[validate_image_size])
    initial_purse = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    remaining_purse = models.PositiveBigIntegerField(validators=[MinValueValidator(0)])
    squad_limit = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(50)])
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["auction", "name"], name="unique_team_name_per_auction"),
        ]

    def __str__(self):
        return self.name


class Category(models.Model):
    auction = models.ForeignKey(Auction, on_delete=models.CASCADE, related_name="categories")
    name = models.CharField(max_length=60)
    description = models.CharField(max_length=180, blank=True)
    color = models.CharField(max_length=7, default="#2563eb", validators=[RegexValidator(r"^#[0-9a-fA-F]{6}$", "Use a six-digit hex color, for example #2563eb.")])
    display_order = models.PositiveSmallIntegerField(default=0)
    bid_increment = models.PositiveBigIntegerField("Bid increment (₹)", default=100, validators=[MinValueValidator(1)], help_text="Amount added to the current bid for players in this category.")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["display_order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["auction", "name"], name="unique_category_name_per_auction"),
        ]

    def __str__(self):
        return self.name


class PlayerProfile(models.Model):
    class Role(models.TextChoices):
        BATTER = "batter", "Batter"
        BOWLER = "bowler", "Bowler"
        ALL_ROUNDER = "all_rounder", "All-rounder"
        WICKETKEEPER = "wicketkeeper", "Wicketkeeper"

    class BattingStyle(models.TextChoices):
        RIGHT = "right", "Right-hand"
        LEFT = "left", "Left-hand"

    class BowlingStyle(models.TextChoices):
        PACE = "pace", "Pace"
        SPIN = "spin", "Spin"
        BOTH = "both", "Pace + spin"
        NONE = "none", "Does not bowl"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    full_name = models.CharField(max_length=120)
    mobile = models.CharField(max_length=16, unique=True, db_index=True)
    mobile_verified_at = models.DateTimeField(null=True, blank=True)
    email = models.EmailField(max_length=254, unique=True, null=True, blank=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    photo = models.ImageField(upload_to="player-photos/", blank=True, validators=[validate_image_size])
    age = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(10), MaxValueValidator(100)])
    society_or_building = models.CharField(max_length=120, blank=True)
    playing_role = models.CharField(max_length=24, choices=Role.choices)
    batting_style = models.CharField(max_length=12, choices=BattingStyle.choices, blank=True)
    bowling_style = models.CharField(max_length=12, choices=BowlingStyle.choices, blank=True)
    experience = models.CharField(max_length=180, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["full_name"]

    def __str__(self):
        return self.full_name


class PlayerRegistration(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    auction = models.ForeignKey(Auction, on_delete=models.CASCADE, related_name="registrations")
    player = models.ForeignKey(PlayerProfile, on_delete=models.CASCADE, related_name="registrations")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    admin_notes = models.CharField(max_length=500, blank=True)
    submitted_at = models.DateTimeField(default=timezone.now)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_registrations")

    class Meta:
        ordering = ["-submitted_at"]
        constraints = [
            models.UniqueConstraint(fields=["auction", "player"], name="unique_player_registration_per_auction"),
        ]

    def __str__(self):
        return f"{self.player.full_name} — {self.auction.name}"


class AuctionLot(models.Model):
    class Status(models.TextChoices):
        AVAILABLE = "available", "Available"
        BIDDING = "bidding", "In auction"
        SOLD = "sold", "Sold"
        WITHDRAWN = "withdrawn", "Withdrawn"

    auction = models.ForeignKey(Auction, on_delete=models.CASCADE, related_name="lots")
    registration = models.ForeignKey(PlayerRegistration, on_delete=models.PROTECT, related_name="lots")
    player = models.ForeignKey(PlayerProfile, on_delete=models.PROTECT, related_name="auction_lots")
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL, related_name="lots")
    base_price = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.AVAILABLE, db_index=True)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["player__full_name"]
        constraints = [
            models.UniqueConstraint(fields=["auction", "player"], name="unique_player_lot_per_auction"),
            models.UniqueConstraint(fields=["registration"], name="unique_auction_lot_registration"),
        ]

    def __str__(self):
        return f"{self.player.full_name} — {self.auction.name}"


class AuctionRound(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"

    auction = models.ForeignKey(Auction, on_delete=models.CASCADE, related_name="rounds")
    number = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=60)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    started_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["auction", "number"], name="unique_auction_round_number"),
        ]

    def __str__(self):
        return f"{self.auction.name} · {self.name}"


class AuctionAttempt(models.Model):
    class Status(models.TextChoices):
        SELECTED = "selected", "Selected"
        BIDDING = "bidding", "Bidding"
        SOLD = "sold", "Sold"
        UNSOLD = "unsold", "Unsold"
        CANCELLED = "cancelled", "Cancelled"

    lot = models.ForeignKey(AuctionLot, on_delete=models.PROTECT, related_name="attempts")
    round = models.ForeignKey(AuctionRound, on_delete=models.PROTECT, related_name="attempts")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SELECTED, db_index=True)
    base_price = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    category_name = models.CharField(max_length=60, blank=True)
    final_price = models.PositiveBigIntegerField(null=True, blank=True)
    winning_team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.SET_NULL, related_name="won_attempts")
    selected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="selected_attempts")
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.lot.player.full_name} · round {self.round.number}"


class AuctionState(models.Model):
    auction = models.OneToOneField(Auction, on_delete=models.CASCADE, related_name="live_state")
    current_attempt = models.ForeignKey(AuctionAttempt, null=True, blank=True, on_delete=models.SET_NULL, related_name="current_in_states")
    featured_attempt = models.ForeignKey(AuctionAttempt, null=True, blank=True, on_delete=models.SET_NULL, related_name="featured_in_states")
    timer_duration_seconds = models.PositiveSmallIntegerField(default=45, validators=[MinValueValidator(10), MaxValueValidator(600)])
    timer_remaining_seconds = models.PositiveSmallIntegerField(default=45, validators=[MaxValueValidator(600)])
    timer_running = models.BooleanField(default=False)
    timer_started_at = models.DateTimeField(null=True, blank=True)
    version = models.PositiveBigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)


class Bid(models.Model):
    attempt = models.ForeignKey(AuctionAttempt, on_delete=models.PROTECT, related_name="bids")
    team = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="bids")
    amount = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    sequence_number = models.PositiveSmallIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="recorded_bids")
    created_at = models.DateTimeField(default=timezone.now)
    idempotency_key = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    is_reversed = models.BooleanField(default=False)
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="reversed_bids")
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversal_reason = models.CharField(max_length=240, blank=True)

    class Meta:
        ordering = ["sequence_number"]
        constraints = [
            models.UniqueConstraint(fields=["attempt", "sequence_number"], name="unique_bid_sequence_per_attempt"),
        ]

    def __str__(self):
        return f"{self.team.name}: ₹{self.amount:,}"


class PlayerSale(models.Model):
    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        REVERSED = "reversed", "Reversed"

    attempt = models.OneToOneField(AuctionAttempt, on_delete=models.PROTECT, related_name="sale")
    auction = models.ForeignKey(Auction, on_delete=models.CASCADE, related_name="sales")
    lot = models.ForeignKey(AuctionLot, on_delete=models.PROTECT, related_name="sales")
    winning_team = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="sales")
    final_price = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.CONFIRMED, db_index=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="confirmed_sales")
    confirmed_at = models.DateTimeField(default=timezone.now)
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="reversed_sales")
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversal_reason = models.CharField(max_length=240, blank=True)

    class Meta:
        ordering = ["-confirmed_at"]
        constraints = [
            models.UniqueConstraint(fields=["auction", "lot"], condition=models.Q(status="confirmed"), name="one_confirmed_sale_per_auction_lot"),
        ]

    def __str__(self):
        return f"{self.lot.player.full_name} → {self.winning_team.name}"


class AuditLog(models.Model):
    auction = models.ForeignKey(Auction, on_delete=models.CASCADE, related_name="audit_events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="auction_audit_events")
    action = models.CharField(max_length=80, db_index=True)
    entity_type = models.CharField(max_length=60, blank=True)
    entity_id = models.CharField(max_length=80, blank=True)
    before_data = models.JSONField(default=dict, blank=True)
    after_data = models.JSONField(default=dict, blank=True)
    reason = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.action} · {self.auction.name}"


class OTPChallenge(models.Model):
    email = models.EmailField(max_length=254, blank=True, db_index=True)
    code_hash = models.CharField(max_length=256, blank=True)
    provider = models.CharField(max_length=20, default="console")
    provider_sid = models.CharField(max_length=100, blank=True)
    ip_fingerprint = models.CharField(max_length=64, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    verified_at = models.DateTimeField(null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"OTP for {self.email}"
