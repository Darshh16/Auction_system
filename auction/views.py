import csv
import io
import re
import secrets
from datetime import datetime
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Sum, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from .forms import AuctionCreateForm, AuctionEditForm, TeamForm, TeamPurseAdjustmentForm, CategoryForm, PlayerProfileForm
from .models import (
    Auction, AuctionState, Team, Category, PlayerProfile, PlayerRegistration,
    AuctionLot, AuctionAttempt, AuctionRound, PlayerSale, Bid, AuditLog,
)
from .services import record_audit, build_admin_snapshot, build_public_snapshot, unsold_lots_for_auction


def staff_required(view_func):
    return login_required(user_passes_test(lambda user: user.is_authenticated and user.is_staff, login_url="login")(view_func))


DEFAULT_CATEGORY_COLORS = ["#2563eb", "#7c3aed", "#ec4899", "#f59e0b"]



def _layout(auction=None, active="dashboard"):
    return {"nav_auction": auction, "active_nav": active}


def _editable_before_live(auction):
    return auction.status in {Auction.Status.DRAFT, Auction.Status.REGISTRATION_OPEN, Auction.Status.READY}


@staff_required
def dashboard(request):
    auctions = list(Auction.objects.prefetch_related("teams", "lots").all())
    active = [a for a in auctions if a.status in {Auction.Status.LIVE, Auction.Status.PAUSED}]
    upcoming = [a for a in auctions if a.status in {Auction.Status.DRAFT, Auction.Status.REGISTRATION_OPEN, Auction.Status.READY}]
    for auction in auctions:
        auction.team_count = auction.teams.count()
        auction.pool_count = auction.lots.exclude(status=AuctionLot.Status.WITHDRAWN).count()
        auction.sold_count = PlayerSale.objects.filter(auction=auction, status=PlayerSale.Status.CONFIRMED).count()
        auction.public_registration_url = request.build_absolute_uri(reverse("registration", args=[auction.pk]))
    totals = {
        "auctions": len(auctions),
        "players": PlayerRegistration.objects.count(),
        "live": len(active),
        "teams": Team.objects.count(),
    }
    return render(request, "auction/dashboard.html", {**_layout(active="dashboard"), "auctions": auctions, "active_auctions": active, "upcoming_auctions": upcoming, "totals": totals})


@staff_required
def auction_new(request):
    form = AuctionCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        names = [line.strip() for line in data["team_names"].splitlines() if line.strip()]
        lowered = [name.casefold() for name in names]
        if len(lowered) != len(set(lowered)):
            form.add_error("team_names", "Team names must be unique within this auction.")
        elif any(len(name) > 100 for name in names):
            form.add_error("team_names", "Team names must be 100 characters or fewer.")
        elif len(names) > 100:
            form.add_error("team_names", "Keep the initial team list to 100 teams or fewer.")
        else:
            with transaction.atomic():
                auction = Auction.objects.create(
                    name=data["name"], league_name=data["league_name"], venue=data["venue"],
                    scheduled_at=data["scheduled_at"], time_zone=data["time_zone"],
                    initial_purse=data["initial_purse"], default_base_price=data["default_base_price"],
                    bid_increment=100, default_squad_limit=data["default_squad_limit"],
                    created_by=request.user,
                )
                AuctionState.objects.create(auction=auction)
                for idx, (name, color) in enumerate(zip(["Category A", "Category B", "Category C", "Category D"], DEFAULT_CATEGORY_COLORS)):
                    Category.objects.create(auction=auction, name=name, color=color, display_order=idx, bid_increment=auction.bid_increment)
                for name in names:
                    Team.objects.create(
                        auction=auction, name=name,
                        initial_purse=auction.initial_purse, remaining_purse=auction.initial_purse,
                        squad_limit=auction.default_squad_limit,
                    )
                record_audit(auction, request.user, "auction_created", "auction", auction.pk,
                             after={"name": auction.name, "teams_created": len(names), "initial_purse": auction.initial_purse})
            messages.success(request, "Auction created. Add teams and approved players, then mark it Ready.")
            return redirect("auction-setup", auction_id=auction.pk)
    return render(request, "auction/auction_form.html", {**_layout(active="auctions"), "form": form, "page_title": "Create an auction", "is_create": True})


@staff_required
def auction_setup(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    form = AuctionEditForm(request.POST or None, instance=auction)
    if request.method == "POST":
        if not _editable_before_live(auction):
            messages.error(request, "Core auction settings are locked after the auction goes live.")
            return redirect("auction-setup", auction_id=auction.pk)
        before = {"name": auction.name, "initial_purse": auction.initial_purse, "bid_increment": auction.bid_increment, "default_base_price": auction.default_base_price, "default_squad_limit": auction.default_squad_limit}
        if form.is_valid():
            updated = form.save(commit=False)
            with transaction.atomic():
                # Common purse and squad rules propagate to every team before the auction goes live.
                if updated.initial_purse != auction.initial_purse:
                    for team in auction.teams.all():
                        team.initial_purse = updated.initial_purse
                        team.remaining_purse = updated.initial_purse
                        team.save(update_fields=["initial_purse", "remaining_purse"])
                if updated.default_squad_limit != auction.default_squad_limit:
                    for team in auction.teams.all():
                        team.squad_limit = updated.default_squad_limit
                        team.save(update_fields=["squad_limit"])
                updated.save()
                record_audit(auction, request.user, "auction_settings_updated", "auction", auction.pk, before=before,
                             after={"name": updated.name, "initial_purse": updated.initial_purse, "bid_increment": updated.bid_increment, "default_base_price": updated.default_base_price, "default_squad_limit": updated.default_squad_limit})
            messages.success(request, "Auction settings saved.")
            return redirect("auction-setup", auction_id=auction.pk)
    counts = {
        "teams": auction.teams.count(),
        "registrations": auction.registrations.count(),
        "approved": auction.registrations.filter(status=PlayerRegistration.Status.APPROVED).count(),
        "pool": auction.lots.count(),
        "available": auction.lots.filter(status=AuctionLot.Status.AVAILABLE).count(),
        "sold": PlayerSale.objects.filter(auction=auction, status=PlayerSale.Status.CONFIRMED).count(),
    }
    return render(request, "auction/auction_setup.html", {**_layout(auction, "setup"), "auction": auction, "form": form, "counts": counts, "can_edit": _editable_before_live(auction)})


@staff_required
def teams_page(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    if request.method == "POST":
        if not _editable_before_live(auction):
            messages.error(request, "Teams are locked after the auction goes live.")
            return redirect("teams", auction_id=auction.pk)
        form = TeamForm(request.POST, request.FILES, initial={"is_active": True})
        if form.is_valid():
            name = form.cleaned_data["name"].strip()
            if Team.objects.filter(auction=auction, name__iexact=name).exists():
                form.add_error("name", "A team with this name already exists in the auction.")
            else:
                team = form.save(commit=False)
                team.auction = auction
                team.name = name
                team.initial_purse = auction.initial_purse
                team.remaining_purse = auction.initial_purse
                team.squad_limit = auction.default_squad_limit
                team.save()
                record_audit(auction, request.user, "team_created", "team", team.pk, after={"name": team.name, "initial_purse": team.initial_purse})
                messages.success(request, f"{team.name} added with a ₹{team.initial_purse:,} purse.")
                return redirect("teams", auction_id=auction.pk)
    else:
        form = TeamForm(initial={"is_active": True})
    team_rows = []
    for team in auction.teams.all():
        spent = PlayerSale.objects.filter(winning_team=team, status=PlayerSale.Status.CONFIRMED).aggregate(total=Sum("final_price"))["total"] or 0
        purchased_count = PlayerSale.objects.filter(
            winning_team=team,
            status=PlayerSale.Status.CONFIRMED,
        ).count()

        squad_count = purchased_count + (1 if team.captain_name.strip() else 0)
        team_rows.append({"team": team, "spent": spent, "squad_count": squad_count})
    return render(request, "auction/teams.html", {**_layout(auction, "teams"), "auction": auction, "form": form, "team_rows": team_rows, "can_edit": _editable_before_live(auction)})


@staff_required
def team_edit(request, auction_id, team_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    team = get_object_or_404(Team, pk=team_id, auction=auction)
    if not _editable_before_live(auction):
        messages.error(request, "Team settings are locked after the auction goes live.")
        return redirect("teams", auction_id=auction.pk)
    if request.method == "POST":
        form = TeamForm(request.POST, request.FILES, instance=team)
        if form.is_valid():
            name = form.cleaned_data["name"].strip()
            if Team.objects.filter(auction=auction, name__iexact=name).exclude(pk=team.pk).exists():
                form.add_error("name", "A team with this name already exists in the auction.")
            else:
                old_name = team.name
                updated = form.save(commit=False)
                updated.name = name
                updated.save()
                record_audit(auction, request.user, "team_updated", "team", team.pk, before={"name": old_name}, after={"name": updated.name})
                messages.success(request, "Team updated.")
                return redirect("teams", auction_id=auction.pk)
    else:
        form = TeamForm(instance=team)
    return render(request, "auction/team_edit.html", {**_layout(auction, "teams"), "auction": auction, "team": team, "form": form})


@staff_required
@require_POST
def team_purse_adjust(request, auction_id, team_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    form = TeamPurseAdjustmentForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a valid remaining purse amount (zero or greater).")
        return redirect("teams", auction_id=auction.pk)

    with transaction.atomic():
        team = get_object_or_404(
            Team.objects.select_for_update(),
            pk=team_id,
            auction=auction,
        )
        old_purse = team.remaining_purse
        new_purse = form.cleaned_data["remaining_purse"]
        team.remaining_purse = new_purse
        team.save(update_fields=["remaining_purse"])
        record_audit(
            auction,
            request.user,
            "team_purse_adjusted",
            "team",
            team.pk,
            before={"remaining_purse": old_purse},
            after={"remaining_purse": new_purse},
            reason="Manual remaining purse adjustment by auctioneer",
        )

    messages.success(request, f"{team.name}'s remaining purse updated to ₹{new_purse:,}.")
    return redirect("teams", auction_id=auction.pk)


@staff_required
@require_POST
def team_toggle(request, auction_id, team_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    team = get_object_or_404(Team, pk=team_id, auction=auction)
    if not _editable_before_live(auction):
        messages.error(request, "Teams are locked after the auction goes live.")
    else:
        team.is_active = not team.is_active
        team.save(update_fields=["is_active"])
        record_audit(auction, request.user, "team_status_changed", "team", team.pk, after={"is_active": team.is_active})
        messages.success(request, f"{team.name} is now {'active' if team.is_active else 'inactive'}.")
    return redirect("teams", auction_id=auction.pk)


@staff_required
def team_detail(request, auction_id, team_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    team = get_object_or_404(Team, pk=team_id, auction=auction)
    sales = PlayerSale.objects.filter(winning_team=team, status=PlayerSale.Status.CONFIRMED).select_related("lot__player", "lot__category", "attempt__round").order_by("confirmed_at")
    spent = sales.aggregate(total=Sum("final_price"))["total"] or 0
    bid_queryset = Bid.objects.filter(team=team, attempt__lot__auction=auction).select_related("attempt__lot__player", "attempt__round").order_by("-created_at")
    bid_page = Paginator(bid_queryset, 50).get_page(request.GET.get("bpage"))
    return render(request, "auction/team_detail.html", {
        **_layout(auction, "teams"), "auction": auction, "team": team,
        "sales": sales, "spent": spent, "remaining": team.remaining_purse,
        "bid_rows": bid_page.object_list, "bid_page": bid_page, "squad_count": sales.count(),
    })


@staff_required
def categories_page(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    if request.method == "POST":
        if not _editable_before_live(auction):
            messages.error(request, "Categories are locked after the auction goes live.")
            return redirect("categories", auction_id=auction.pk)
        form = CategoryForm(request.POST)
        if form.is_valid():
            name = form.cleaned_data["name"].strip()
            if Category.objects.filter(auction=auction, name__iexact=name).exists():
                form.add_error("name", "A category with this name already exists.")
            else:
                category = form.save(commit=False)
                category.auction = auction
                category.name = name
                category.save()
                record_audit(auction, request.user, "category_created", "category", category.pk, after={"name": category.name, "bid_increment": category.bid_increment})
                messages.success(request, f"{category.name} created.")
                return redirect("categories", auction_id=auction.pk)
    else:
        form = CategoryForm(initial={"color": "#2563eb", "is_active": True, "display_order": auction.categories.count(), "bid_increment": auction.bid_increment})
    rows = []
    for category in auction.categories.all():
        rows.append({"category": category, "player_count": AuctionLot.objects.filter(category=category).count()})
    return render(request, "auction/categories.html", {**_layout(auction, "categories"), "auction": auction, "form": form, "rows": rows, "can_edit": _editable_before_live(auction)})


@staff_required
def category_edit(request, auction_id, category_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    category = get_object_or_404(Category, pk=category_id, auction=auction)
    if not _editable_before_live(auction):
        messages.error(request, "Categories are locked after the auction goes live.")
        return redirect("categories", auction_id=auction.pk)
    if request.method == "POST":
        form = CategoryForm(request.POST, instance=category)
        if form.is_valid():
            name = form.cleaned_data["name"].strip()
            if Category.objects.filter(auction=auction, name__iexact=name).exclude(pk=category.pk).exists():
                form.add_error("name", "A category with this name already exists.")
            else:
                before = {"name": category.name, "bid_increment": category.bid_increment}
                updated = form.save(commit=False)
                updated.name = name
                updated.save()
                record_audit(auction, request.user, "category_updated", "category", category.pk, before=before, after={"name": updated.name, "bid_increment": updated.bid_increment})
                messages.success(request, "Category updated. Existing player attempts keep their category snapshot.")
                return redirect("categories", auction_id=auction.pk)
    else:
        form = CategoryForm(instance=category)
    return render(request, "auction/category_edit.html", {**_layout(auction, "categories"), "auction": auction, "category": category, "form": form})


@staff_required
def players_page(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    registrations = auction.registrations.select_related("player").all()
    status = request.GET.get("status", "")
    role = request.GET.get("role", "")
    search = request.GET.get("q", "").strip()
    if status:
        registrations = registrations.filter(status=status)
    if role:
        registrations = registrations.filter(player__playing_role=role)
    if search:
        registrations = registrations.filter(Q(player__full_name__icontains=search) | Q(player__mobile__icontains=search))
    page_obj = Paginator(registrations, 25).get_page(request.GET.get("page"))
    rows = []
    for registration in page_obj.object_list:
        lot = AuctionLot.objects.filter(registration=registration).select_related("category").first()
        rows.append({"registration": registration, "lot": lot})
    return render(request, "auction/players.html", {
        **_layout(auction, "players"), "auction": auction, "rows": rows, "page_obj": page_obj,
        "categories": auction.categories.filter(is_active=True), "status_filter": status,
        "role_filter": role, "query": search,
        "status_choices": PlayerRegistration.Status.choices,
        "role_choices": PlayerProfile.Role.choices,
        "counts": {"all": auction.registrations.count(), "pending": auction.registrations.filter(status="pending").count(), "approved": auction.registrations.filter(status="approved").count(), "pool": auction.lots.count()},
    })


@staff_required
@require_POST
def review_registration(request, auction_id, registration_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    registration = get_object_or_404(PlayerRegistration.objects.select_related("player"), pk=registration_id, auction=auction)
    action = request.POST.get("action", "").strip()
    if action not in {"approve", "reject"}:
        messages.error(request, "Choose approve or reject.")
    elif registration.lots.exists() and action == "reject":
        messages.error(request, "Remove this player from the auction pool before rejecting the registration.")
    else:
        old_status = registration.status
        registration.status = PlayerRegistration.Status.APPROVED if action == "approve" else PlayerRegistration.Status.REJECTED
        registration.reviewed_at = timezone.now()
        registration.reviewed_by = request.user
        registration.admin_notes = request.POST.get("admin_notes", "").strip()[:500]
        registration.save(update_fields=["status", "reviewed_at", "reviewed_by", "admin_notes"])
        action_name = "approved" if action == "approve" else "rejected"
        record_audit(auction, request.user, f"registration_{action_name}", "registration", registration.pk, before={"status": old_status}, after={"status": registration.status})
        messages.success(request, f"{registration.player.full_name} was {action_name}.")
    return redirect("players", auction_id=auction.pk)


@staff_required
@require_POST
def add_to_pool(request, auction_id, registration_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    registration = get_object_or_404(
        PlayerRegistration.objects.select_related("player"),
        pk=registration_id,
        auction=auction,
    )

    if not _editable_before_live(auction):
        messages.error(request, "The auction pool is locked after the auction goes live.")
        return redirect("players", auction_id=auction.pk)

    if registration.status != PlayerRegistration.Status.APPROVED:
        messages.error(request, "Approve this registration before adding it to the auction pool.")
        return redirect("players", auction_id=auction.pk)

    if AuctionLot.objects.filter(auction=auction, player=registration.player).exists():
        messages.info(request, "This player is already in the auction pool.")
        return redirect("players", auction_id=auction.pk)

    category = get_object_or_404(
        Category,
        pk=request.POST.get("category_id"),
        auction=auction,
        is_active=True,
    )

    try:
        base_price = int(request.POST.get("base_price", auction.default_base_price))
    except (TypeError, ValueError):
        base_price = 0

    if base_price < 1 or base_price > auction.initial_purse:
        messages.error(
            request,
            f"Base price must be between ₹1 and the team purse (₹{auction.initial_purse:,}).",
        )
    else:
        lot = AuctionLot.objects.create(
            auction=auction,
            registration=registration,
            player=registration.player,
            category=category,
            base_price=base_price,
        )

        record_audit(
            auction,
            request.user,
            "player_added_to_pool",
            "lot",
            lot.pk,
            after={
                "player": registration.player.full_name,
                "category": category.name,
                "base_price": base_price,
            },
        )

        messages.success(request, f"{registration.player.full_name} added to the auction pool.")

    return redirect("players", auction_id=auction.pk)



@staff_required
@require_POST
def update_lot(request, auction_id, lot_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    lot = get_object_or_404(AuctionLot, pk=lot_id, auction=auction)

    if not _editable_before_live(auction):
        messages.error(request, "The auction pool is locked after the auction goes live.")

    elif lot.status in {AuctionLot.Status.SOLD, AuctionLot.Status.WITHDRAWN}:
        messages.error(request, "Sold or withdrawn players cannot be edited.")

    elif lot.status == AuctionLot.Status.BIDDING:
        messages.error(request, "A player currently on the block cannot be edited.")

    else:
        category = get_object_or_404(
            Category,
            pk=request.POST.get("category_id"),
            auction=auction,
            is_active=True,
        )

        try:
            price = int(request.POST.get("base_price", lot.base_price))
        except (TypeError, ValueError):
            price = 0

        if price < 1 or price > auction.initial_purse:
            messages.error(request, f"Base price must be between ₹1 and ₹{auction.initial_purse:,}.")
        else:
            before = {
                "category": lot.category.name if lot.category_id else "",
                "base_price": lot.base_price,
            }

            lot.category = category
            lot.base_price = price
            lot.save(update_fields=["category", "base_price"])

            record_audit(
                auction,
                request.user,
                "auction_lot_updated",
                "lot",
                lot.pk,
                before=before,
                after={"category": category.name, "base_price": price},
            )

            messages.success(request, f"{lot.player.full_name}'s auction-pool details saved.")

    return redirect("players", auction_id=auction.pk)


@staff_required
@require_POST
def remove_from_pool(request, auction_id, lot_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    lot = get_object_or_404(AuctionLot.objects.select_related("player"), pk=lot_id, auction=auction)
    if lot.status != AuctionLot.Status.AVAILABLE or lot.attempts.exists():
        messages.error(request, "Only a player who has never been brought to auction can be removed from the pool.")
    else:
        lot.status = AuctionLot.Status.WITHDRAWN
        lot.save(update_fields=["status"])
        record_audit(auction, request.user, "player_withdrawn_from_pool", "lot", lot.pk, after={"player": lot.player.full_name})
        messages.success(request, f"{lot.player.full_name} was withdrawn from the pool.")
    return redirect("players", auction_id=auction.pk)


@staff_required
def player_edit(request, auction_id, registration_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    registration = get_object_or_404(PlayerRegistration.objects.select_related("player"), pk=registration_id, auction=auction)
    player = registration.player
    if request.method == "POST":
        form = PlayerProfileForm(request.POST, request.FILES, instance=player)
        if form.is_valid():
            form.save()
            registration.admin_notes = request.POST.get("admin_notes", registration.admin_notes).strip()[:500]
            registration.save(update_fields=["admin_notes"])
            record_audit(auction, request.user, "player_profile_updated", "player", player.pk, after={"name": player.full_name})
            messages.success(request, "Player profile updated.")
            return redirect("players", auction_id=auction.pk)
    else:
        form = PlayerProfileForm(instance=player)
    return render(request, "auction/player_edit.html", {**_layout(auction, "players"), "auction": auction, "registration": registration, "form": form})


@staff_required
def reports_page(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    sales = PlayerSale.objects.filter(auction=auction, status=PlayerSale.Status.CONFIRMED).select_related("lot__player", "winning_team", "attempt__round")
    spent = sales.aggregate(total=Sum("final_price"))["total"] or 0
    teams = []
    for team in auction.teams.all():
        team_sales = sales.filter(winning_team=team)
        team_spent = team_sales.aggregate(total=Sum("final_price"))["total"] or 0
        teams.append({"team": team, "spent": team_spent, "remaining": team.remaining_purse, "count": team_sales.count(), "sales": team_sales})
    available_lots = auction.lots.filter(status=AuctionLot.Status.AVAILABLE)
    unsold_count = unsold_lots_for_auction(auction).count()
    unauctioned = max(0, available_lots.count() - unsold_count)
    sold_page = Paginator(sales.order_by("-confirmed_at"), 50).get_page(request.GET.get("sold_page"))
    return render(request, "auction/reports.html", {
        **_layout(auction, "reports"), "auction": auction, "teams": teams, "sales": sales.order_by("-confirmed_at"), "sold_page": sold_page,
        "spent": spent, "sold_count": sales.count(), "unauctioned": unauctioned,
        "unsold_count": unsold_count,
        "bids_count": Bid.objects.filter(attempt__lot__auction=auction).count(),
    })


def _csv_safe(value):
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


@staff_required
def export_csv(request, auction_id, report):
    auction = get_object_or_404(Auction, pk=auction_id)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{re.sub(r"[^a-zA-Z0-9_-]", "_", auction.name)}-{report}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    if report == "squads":
        writer.writerow(["Team", "Player", "Role", "Category", "Sale price (INR)", "Round", "Purchase timestamp"])
        sales = PlayerSale.objects.filter(auction=auction, status=PlayerSale.Status.CONFIRMED).select_related("winning_team", "lot__player", "lot__category", "attempt__round").order_by("winning_team__name", "confirmed_at")
        for sale in sales:
            writer.writerow([_csv_safe(sale.winning_team.name), _csv_safe(sale.lot.player.full_name), sale.lot.player.get_playing_role_display(), sale.attempt.category_name or (sale.lot.category.name if sale.lot.category_id else ""), sale.final_price, sale.attempt.round.number, timezone.localtime(sale.confirmed_at).isoformat()])
    elif report == "purse":
        writer.writerow(["Team", "Initial purse (INR)", "Total spent (INR)", "Remaining purse (INR)", "Squad count", "Squad limit"])
        for team in auction.teams.all():
            team_sales = PlayerSale.objects.filter(winning_team=team, status=PlayerSale.Status.CONFIRMED)
            spent = team_sales.aggregate(total=Sum("final_price"))["total"] or 0
            writer.writerow([_csv_safe(team.name), team.initial_purse, spent, team.remaining_purse, team_sales.count(), team.squad_limit])
    elif report == "sold":
        writer.writerow(["Player", "Team", "Final price (INR)", "Category", "Role", "Round", "Timestamp"])
        for sale in PlayerSale.objects.filter(auction=auction, status=PlayerSale.Status.CONFIRMED).select_related("lot__player", "lot__category", "winning_team", "attempt__round").order_by("confirmed_at"):
            writer.writerow([_csv_safe(sale.lot.player.full_name), _csv_safe(sale.winning_team.name), sale.final_price, sale.attempt.category_name or (sale.lot.category.name if sale.lot.category_id else ""), sale.lot.player.get_playing_role_display(), sale.attempt.round.number, timezone.localtime(sale.confirmed_at).isoformat()])
    elif report == "unsold":
        writer.writerow(["Player", "Category", "Base price (INR)", "Rounds attempted"])
        for lot in auction.lots.filter(status=AuctionLot.Status.AVAILABLE).select_related("player", "category").prefetch_related("attempts"):
            last = lot.attempts.order_by("-created_at").first()
            if last and last.status == AuctionAttempt.Status.UNSOLD:
                writer.writerow([_csv_safe(lot.player.full_name), last.category_name or (lot.category.name if lot.category_id else ""), last.base_price, lot.attempts.count()])
    elif report == "registrations":
        writer.writerow(["Player", "Mobile", "Registration status", "Role", "Age", "Society/building", "Submitted at", "Pool status", "Category", "Base price (INR)"])
        for reg in auction.registrations.select_related("player").order_by("submitted_at"):
            lot = AuctionLot.objects.filter(registration=reg).select_related("category").first()
            writer.writerow([_csv_safe(reg.player.full_name), reg.player.mobile, reg.get_status_display(), reg.player.get_playing_role_display(), reg.player.age or "", _csv_safe(reg.player.society_or_building), timezone.localtime(reg.submitted_at).isoformat(), lot.get_status_display() if lot else "Not in pool", lot.category.name if lot and lot.category_id else "", lot.base_price if lot else ""])
    elif report == "bids":
        writer.writerow(["Player", "Round", "Team", "Bid amount (INR)", "Sequence", "Timestamp", "Reversed", "Reversal reason"])
        bids = Bid.objects.filter(attempt__lot__auction=auction).select_related("attempt__lot__player", "attempt__round", "team").order_by("attempt__created_at", "sequence_number")
        for bid in bids:
            writer.writerow([_csv_safe(bid.attempt.lot.player.full_name), bid.attempt.round.number, _csv_safe(bid.team.name), bid.amount, bid.sequence_number, timezone.localtime(bid.created_at).isoformat(), "Yes" if bid.is_reversed else "No", _csv_safe(bid.reversal_reason)])
    else:
        raise Http404("Unknown report.")
    return response


@staff_required
def audit_page(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    events = Paginator(auction.audit_events.select_related("actor").all(), 50).get_page(request.GET.get("page"))
    return render(request, "auction/audit.html", {**_layout(auction, "reports"), "auction": auction, "events": events})


@staff_required
def console_page(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    if not hasattr(auction, "live_state"):
        AuctionState.objects.get_or_create(auction=auction)
    display_url = request.build_absolute_uri(reverse("projector", args=[auction.pk, auction.display_token]))
    return render(request, "auction/console.html", {**_layout(auction, "console"), "auction": auction, "display_url": display_url})


def _valid_display_token(auction, token):
    return secrets.compare_digest(auction.display_token, str(token or ""))


def projector_page(request, auction_id, token):
    auction = get_object_or_404(Auction, pk=auction_id)
    if not _valid_display_token(auction, token):
        raise Http404
    return render(request, "auction/projector.html", {"auction": auction, "display_token": token})


def registration_page(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    return render(request, "auction/registration.html", {"auction": auction, "registration_open": auction.status == Auction.Status.REGISTRATION_OPEN})

