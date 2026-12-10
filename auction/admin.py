from django.contrib import admin
from .models import (
    Auction, Team, Category, PlayerProfile, PlayerRegistration, AuctionLot,
    AuctionRound, AuctionAttempt, AuctionState, Bid, PlayerSale, AuditLog, OTPChallenge,
)


class ReadOnlyModelAdmin(admin.ModelAdmin):
    """Inspection only. Live changes must pass through the audited domain services."""
    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Auction)
class AuctionAdmin(ReadOnlyModelAdmin):
    list_display = ("name", "league_name", "scheduled_at", "status", "initial_purse", "created_at")
    list_filter = ("status", "time_zone")
    search_fields = ("name", "league_name", "venue")


@admin.register(PlayerProfile)
class PlayerProfileAdmin(ReadOnlyModelAdmin):
    list_display = ("full_name", "mobile", "playing_role", "mobile_verified_at")
    search_fields = ("full_name", "mobile", "society_or_building")


@admin.register(AuditLog)
class AuditLogAdmin(ReadOnlyModelAdmin):
    list_display = ("created_at", "auction", "action", "actor", "entity_type", "entity_id")
    list_filter = ("action", "created_at")
    search_fields = ("auction__name", "action", "entity_id", "reason")


@admin.register(OTPChallenge)
class OTPChallengeAdmin(ReadOnlyModelAdmin):
    list_display = (
        "email",
        "provider",
        "attempts",
        "expires_at",
        "verified_at",
        "consumed_at",
        "created_at",
    )
    exclude = ("code_hash", "provider_sid", "ip_fingerprint")
    search_fields = ("email",)


for model in [Team, Category, PlayerRegistration, AuctionLot, AuctionRound, AuctionAttempt, AuctionState, Bid, PlayerSale]:
    admin.site.register(model, ReadOnlyModelAdmin)
