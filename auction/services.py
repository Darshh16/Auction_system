"""Transactional auction domain logic and safe display serializers.

Every live mutation is validated here (never trusted to the browser), performed
inside one database transaction, and recorded in an append-only audit trail.
"""
from datetime import timedelta
from uuid import UUID
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Min, OuterRef, Q, Subquery, Sum
from django.utils import timezone
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from .models import (
    Auction, AuctionState, AuctionRound, AuctionAttempt, AuctionLot, Team,
    Bid, PlayerSale, PlayerRegistration, AuditLog,
)


class DomainError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def group_name(auction_id):
    return f"auction_{str(auction_id).replace('-', '')}"


def publish_update(auction_id, version=None):
    """Best-effort broadcast. The database remains authoritative if Redis is down."""
    try:
        layer = get_channel_layer()
        if not layer:
            return
        async_to_sync(layer.group_send)(
            group_name(auction_id),
            {"type": "auction.update", "version": version or 0},
        )
    except Exception:
        # Do not turn a committed bid into a false failure because the socket layer
        # is temporarily unavailable. Clients also re-fetch on reconnect/poll.
        return


def record_audit(auction, actor, action, entity_type="", entity_id="", before=None, after=None, reason=""):
    return AuditLog.objects.create(
        auction=auction,
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id or ""),
        before_data=before or {},
        after_data=after or {},
        reason=reason or "",
    )


def _state_locked(auction_id):
    auction = Auction.objects.select_for_update().get(pk=auction_id)
    state, _ = AuctionState.objects.get_or_create(auction=auction)
    state = AuctionState.objects.select_for_update().get(pk=state.pk)
    return auction, state


def _touch(state):
    state.version += 1
    state.save(update_fields=["version", "updated_at", "current_attempt", "featured_attempt", "timer_duration_seconds", "timer_remaining_seconds", "timer_running", "timer_started_at"])
    return state.version


def _require_status(auction, *statuses):
    if auction.status not in statuses:
        names = ", ".join(Auction.Status(s).label for s in statuses)
        raise DomainError(f"This action is available only when the auction is {names}.", 409)


def _timer_remaining(state, now=None):
    now = now or timezone.now()
    remaining = state.timer_remaining_seconds
    if state.timer_running and state.timer_started_at:
        elapsed = int((now - state.timer_started_at).total_seconds())
        remaining = max(0, remaining - elapsed)
    return max(0, int(remaining))


def _current_bid(attempt):
    if not attempt:
        return None
    return attempt.bids.filter(is_reversed=False).select_related("team").order_by("-sequence_number").first()


def _captain_count(team):
    """Count the pre-assigned captain as one member of the team's squad."""
    return 1 if (team.captain_name or "").strip() else 0


def _team_squad_count(team):
    """Confirmed auction purchases plus the team's pre-assigned captain."""
    purchased_count = PlayerSale.objects.filter(
        winning_team=team,
        status=PlayerSale.Status.CONFIRMED,
    ).count()
    return purchased_count + _captain_count(team)


def _minimum_reserve_for_slots(auction, slots_needed):
    """Minimum purse to reserve for remaining slots using the cheapest eligible lots."""
    if slots_needed <= 0:
        return 0

    # Include both untouched lots and previously-unsold lots. The current lot is
    # already BIDDING, so it is naturally excluded from this remaining pool.
    future_lots = AuctionLot.objects.filter(
        auction=auction,
        status=AuctionLot.Status.AVAILABLE,
        registration__status=PlayerRegistration.Status.APPROVED,
    )
    available_count = future_lots.count()
    if available_count < slots_needed:
        raise DomainError(
            f"Only {available_count} eligible players remain, but "
            f"{slots_needed} more squad slots must be filled."
        )

    minimum_price = future_lots.aggregate(minimum=Min("base_price"))["minimum"]
    if minimum_price is None:
        raise DomainError("Unable to calculate the minimum remaining player price.")
    return minimum_price * slots_needed


def _current_round(auction):
    return auction.rounds.filter(status=AuctionRound.Status.ACTIVE).order_by("-number").first()


def _latest_attempt_query():
    return AuctionAttempt.objects.filter(lot_id=OuterRef("pk")).order_by("-created_at", "-pk")


def unsold_lots_for_auction(auction):
    latest_status = Subquery(_latest_attempt_query().values("status")[:1])
    return AuctionLot.objects.filter(auction=auction, status=AuctionLot.Status.AVAILABLE).annotate(
        latest_attempt_status=latest_status,
    ).filter(latest_attempt_status=AuctionAttempt.Status.UNSOLD)


def available_lots_for_auction(auction):
    latest_status = Subquery(_latest_attempt_query().values("status")[:1])
    latest_round = Subquery(_latest_attempt_query().values("round__number")[:1])
    return AuctionLot.objects.filter(
        auction=auction, status=AuctionLot.Status.AVAILABLE,
        registration__status=PlayerRegistration.Status.APPROVED,
    ).annotate(latest_attempt_status=latest_status, latest_attempt_round=latest_round).filter(
        Q(latest_attempt_status__isnull=True) | ~Q(latest_attempt_status=AuctionAttempt.Status.UNSOLD)
    )


def _validate_expected_version(state, payload):
    expected = payload.get("expected_version")
    if expected in (None, ""):
        return
    try:
        expected = int(expected)
    except (TypeError, ValueError):
        raise DomainError("The console version is invalid. Refresh and try again.", 409)
    if expected != state.version:
        raise DomainError("The auction changed on another screen. The latest state has been refreshed; please review and try again.", 409)


def execute_action(auction_id, actor, action, payload=None):
    """Run one named mutation and return a user-facing result message."""
    payload = payload or {}
    changed = False
    message = "Auction state is up to date."
    version = None

    with transaction.atomic():
        auction, state = _state_locked(auction_id)

        if action == "open-registration":
            _require_status(auction, Auction.Status.DRAFT, Auction.Status.READY)
            auction.status = Auction.Status.REGISTRATION_OPEN
            auction.save(update_fields=["status", "updated_at"])
            record_audit(auction, actor, "registration_opened", "auction", auction.pk, before={"status": Auction.Status.DRAFT}, after={"status": auction.status})
            message = "Player registration is now open."
            changed = True

        elif action == "close-registration":
            _require_status(auction, Auction.Status.REGISTRATION_OPEN)
            auction.status = Auction.Status.DRAFT
            auction.save(update_fields=["status", "updated_at"])
            record_audit(auction, actor, "registration_closed", "auction", auction.pk, before={"status": Auction.Status.REGISTRATION_OPEN}, after={"status": auction.status})
            message = "Player registration is closed."
            changed = True

        elif action == "mark-ready":
            _require_status(auction, Auction.Status.DRAFT, Auction.Status.REGISTRATION_OPEN)
            if auction.teams.filter(is_active=True).count() < 2:
                raise DomainError("Add at least two active teams before marking the auction Ready.")
            if not auction.lots.filter(status=AuctionLot.Status.AVAILABLE).exists():
                raise DomainError("Add at least one approved player to the auction pool first.")
            before = auction.status
            auction.status = Auction.Status.READY
            auction.save(update_fields=["status", "updated_at"])
            record_audit(auction, actor, "auction_marked_ready", "auction", auction.pk, before={"status": before}, after={"status": auction.status})
            message = "Auction is Ready. Review the teams and pool, then start when the room is set."
            changed = True

        elif action == "start-auction":
            _require_status(auction, Auction.Status.READY)
            active_teams = auction.teams.filter(is_active=True)
            if active_teams.count() != 6:
                raise DomainError("Exactly six active teams are required for SPL-9.")
            for team in active_teams:
                if not (team.captain_name or "").strip():
                    raise DomainError(f"Please assign a captain to {team.name} before starting.")
                if not (team.captain_mobile or "").strip():
                    raise DomainError(f"Please enter the captain's mobile number for {team.name}.")
                if team.squad_limit != 9:
                    raise DomainError(
                        f"{team.name} must have a squad limit of 9, including its captain."
                    )
            if not auction.lots.filter(status=AuctionLot.Status.AVAILABLE).exists():
                raise DomainError("There are no available players in the auction pool.")
            if not auction.rounds.exists():
                AuctionRound.objects.create(auction=auction, number=1, name="Round 1")
            auction.status = Auction.Status.LIVE
            auction.save(update_fields=["status", "updated_at"])
            record_audit(auction, actor, "auction_started", "auction", auction.pk, before={"status": Auction.Status.READY}, after={"status": Auction.Status.LIVE})
            message = "Auction is live. The Auction Master is in control."
            changed = True

        elif action == "pause":
            _require_status(auction, Auction.Status.LIVE)
            before = {"status": auction.status, "timer_remaining": _timer_remaining(state)}
            if state.timer_running:
                state.timer_remaining_seconds = _timer_remaining(state)
                state.timer_running = False
                state.timer_started_at = None
            auction.status = Auction.Status.PAUSED
            auction.save(update_fields=["status", "updated_at"])
            record_audit(auction, actor, "auction_paused", "auction", auction.pk, before=before, after={"status": auction.status, "timer_remaining": state.timer_remaining_seconds})
            message = "Auction paused. The timer has stopped and its remaining time is saved."
            changed = True

        elif action == "resume":
            _require_status(auction, Auction.Status.PAUSED)
            auction.status = Auction.Status.LIVE
            auction.save(update_fields=["status", "updated_at"])
            record_audit(auction, actor, "auction_resumed", "auction", auction.pk, before={"status": Auction.Status.PAUSED}, after={"status": Auction.Status.LIVE})
            message = "Auction resumed. Timer remains stopped until you start it."
            changed = True

        elif action == "new-round":
            _require_status(auction, Auction.Status.LIVE)
            if state.current_attempt_id:
                raise DomainError("Finish or return the current player before opening another round.")
            old_round = _current_round(auction)
            next_number = (auction.rounds.order_by("-number").values_list("number", flat=True).first() or 0) + 1
            if old_round:
                old_round.status = AuctionRound.Status.COMPLETED
                old_round.ended_at = timezone.now()
                old_round.save(update_fields=["status", "ended_at"])
            new_round = AuctionRound.objects.create(auction=auction, number=next_number, name=f"Round {next_number}")
            record_audit(auction, actor, "auction_round_started", "round", new_round.pk, before={"previous_round": old_round.number if old_round else None}, after={"round": new_round.number})
            message = f"Round {new_round.number} is open. Unsold players can be selected again."
            changed = True

        elif action == "select-player":
            _require_status(auction, Auction.Status.LIVE)
            if state.current_attempt_id:
                raise DomainError("Finish or return the current player before selecting another.")
            try:
                lot = (
                    AuctionLot.objects
                    .select_for_update(of=("self",))
                    .select_related("player", "category", "registration")
                    .get(
                        pk=payload.get("lot_id"),
                        auction=auction
                    )
                )
            except (AuctionLot.DoesNotExist, ValueError, TypeError):
                raise DomainError("That player is not in this auction pool.", 404)
            if lot.status != AuctionLot.Status.AVAILABLE:
                raise DomainError("This player is not available for selection.", 409)
            if lot.registration.status != PlayerRegistration.Status.APPROVED:
                raise DomainError("Only approved players can be brought to auction.", 409)
            if not lot.category_id or not lot.category.is_active:
                raise DomainError("Assign an active category to this player before selecting them.")
            current_round = _current_round(auction)
            if not current_round:
                raise DomainError("Start the auction round before selecting a player.", 409)
            last_attempt = lot.attempts.select_related("round").order_by("-created_at").first()
            if last_attempt and last_attempt.status == AuctionAttempt.Status.UNSOLD and current_round.number <= last_attempt.round.number:
                raise DomainError("This player was marked Unsold in the current round. Start a later round before bringing them back.", 409)
            attempt = AuctionAttempt.objects.create(lot=lot, round=current_round, base_price=lot.base_price, category_name=lot.category.name, selected_by=actor)
            lot.status = AuctionLot.Status.BIDDING
            lot.save(update_fields=["status"])
            state.current_attempt = attempt
            state.featured_attempt = attempt
            state.timer_running = False
            state.timer_started_at = None
            state.timer_remaining_seconds = state.timer_duration_seconds
            record_audit(auction, actor, "player_selected", "attempt", attempt.pk, after={"player": lot.player.full_name, "base_price": attempt.base_price, "round": current_round.number})
            message = f"{lot.player.full_name} is on the block."
            changed = True

        elif action == "start-bidding":
            _require_status(auction, Auction.Status.LIVE)
            attempt = state.current_attempt
            if not attempt:
                raise DomainError("Select a player before starting bidding.")
            attempt = AuctionAttempt.objects.select_for_update().select_related("lot__player").get(pk=attempt.pk)
            if attempt.status != AuctionAttempt.Status.SELECTED:
                raise DomainError("Bidding has already started for this player.", 409)
            attempt.status = AuctionAttempt.Status.BIDDING
            attempt.save(update_fields=["status"])
            record_audit(auction, actor, "bidding_started", "attempt", attempt.pk, before={"status": AuctionAttempt.Status.SELECTED}, after={"status": attempt.status})
            message = f"Bidding is open for {attempt.lot.player.full_name}. First bid: ₹{attempt.base_price:,}."
            changed = True

        elif action == "bid":
            _require_status(auction, Auction.Status.LIVE)
            attempt = state.current_attempt
            if not attempt or attempt.status != AuctionAttempt.Status.BIDDING:
                raise DomainError("There is no active bidding lot.", 409)
            try:
                idem = UUID(str(payload.get("idempotency_key", "")))
            except (ValueError, TypeError, AttributeError):
                raise DomainError("Missing or invalid bid request key. Refresh and try again.")
            existing = Bid.objects.filter(idempotency_key=idem).select_related("team").first()
            if existing:
                if existing.attempt.lot.auction_id != auction.pk:
                    raise DomainError("This request key belongs to a different auction.", 409)
                message = f"Bid already recorded: {existing.team.name} at ₹{existing.amount:,}."
                version = state.version
            else:
                _validate_expected_version(state, payload)
                try:
                    team = Team.objects.select_for_update().get(pk=payload.get("team_id"), auction=auction)
                except (Team.DoesNotExist, ValueError, TypeError):
                    raise DomainError("That team does not belong to this auction.", 404)
                if not team.is_active:
                    raise DomainError("This team is inactive and cannot bid.")
                last_bid = _current_bid(attempt)
                if last_bid and last_bid.team_id == team.pk:
                    raise DomainError("The leading team cannot bid again until another team takes the lead.")
                next_amount = attempt.base_price if not last_bid else last_bid.amount + auction.bid_increment
                squad_count = _team_squad_count(team)
                if squad_count >= team.squad_limit:
                    raise DomainError(f"{team.name} has reached its squad limit of {team.squad_limit}.")

                remaining_slots = team.squad_limit - squad_count - 1
                reserve_amount = _minimum_reserve_for_slots(auction, remaining_slots)
                required_amount = next_amount + reserve_amount
                if team.remaining_purse < required_amount:
                    raise DomainError(
                        f"{team.name} needs ₹{required_amount:,} to place this bid while "
                        f"keeping enough purse for its remaining players. "
                        f"Available purse: ₹{team.remaining_purse:,}."
                    )
                sequence = (attempt.bids.aggregate(m=Max("sequence_number"))["m"] or 0) + 1
                try:
                    # A nested savepoint lets us safely handle an idempotency-key race.
                    with transaction.atomic():
                        bid = Bid.objects.create(
                            attempt=attempt, team=team, amount=next_amount,
                            sequence_number=sequence, created_by=actor, idempotency_key=idem,
                        )
                except IntegrityError:
                    duplicate = Bid.objects.filter(idempotency_key=idem).select_related("team").first()
                    if not duplicate:
                        raise
                    message = f"Bid already recorded: {duplicate.team.name} at ₹{duplicate.amount:,}."
                    version = state.version
                else:
                    record_audit(auction, actor, "bid_accepted", "bid", bid.pk, after={"team": team.name, "amount": bid.amount, "sequence": sequence})
                    message = f"{team.name} leads at ₹{bid.amount:,}."
                    changed = True

        elif action == "sell":
            _require_status(auction, Auction.Status.LIVE)
            _validate_expected_version(state, payload)
            attempt = state.current_attempt
            if not attempt or attempt.status != AuctionAttempt.Status.BIDDING:
                raise DomainError("There is no player currently open for sale.", 409)
            attempt = AuctionAttempt.objects.select_for_update().select_related("lot__player").get(pk=attempt.pk)
            winning_bid = _current_bid(attempt)
            if not winning_bid:
                raise DomainError("A player cannot be marked Sold without an accepted bid.")
            team = Team.objects.select_for_update().get(pk=winning_bid.team_id)
            if team.remaining_purse < winning_bid.amount:
                raise DomainError("The winning team no longer has enough purse. Refresh and review.", 409)
            squad_count = _team_squad_count(team)
            if squad_count >= team.squad_limit:
                raise DomainError("The winning team has reached its squad limit. The sale was not recorded.", 409)
            remaining_slots = team.squad_limit - squad_count - 1
            reserve_amount = _minimum_reserve_for_slots(auction, remaining_slots)
            if team.remaining_purse - winning_bid.amount < reserve_amount:
                raise DomainError(
                    "This sale would leave insufficient purse for the team's remaining players.",
                    409,
                )
            before = {"team_remaining": team.remaining_purse, "lot_status": attempt.lot.status}
            team.remaining_purse -= winning_bid.amount
            team.save(update_fields=["remaining_purse"])
            sale = PlayerSale.objects.create(
                attempt=attempt, auction=auction, lot=attempt.lot, winning_team=team,
                final_price=winning_bid.amount, confirmed_by=actor,
            )
            attempt.status = AuctionAttempt.Status.SOLD
            attempt.final_price = winning_bid.amount
            attempt.winning_team = team
            attempt.closed_at = timezone.now()
            attempt.save(update_fields=["status", "final_price", "winning_team", "closed_at"])
            attempt.lot.status = AuctionLot.Status.SOLD
            attempt.lot.save(update_fields=["status"])
            state.current_attempt = None
            state.featured_attempt = attempt
            state.timer_running = False
            state.timer_started_at = None
            record_audit(auction, actor, "player_sold", "sale", sale.pk, before=before, after={"player": attempt.lot.player.full_name, "team": team.name, "price": sale.final_price, "team_remaining": team.remaining_purse})
            message = f"Sold! {attempt.lot.player.full_name} joins {team.name} for ₹{sale.final_price:,}."
            changed = True

        elif action == "unsold":
            _require_status(auction, Auction.Status.LIVE)
            _validate_expected_version(state, payload)
            attempt = state.current_attempt
            if not attempt or attempt.status not in (AuctionAttempt.Status.SELECTED, AuctionAttempt.Status.BIDDING):
                raise DomainError("There is no active player to mark Unsold.", 409)
            if _current_bid(attempt):
                raise DomainError("This player has an active accepted bid. Sell to the leading team or undo the latest bid before using Unsold.")
            attempt = AuctionAttempt.objects.select_for_update().select_related("lot__player").get(pk=attempt.pk)
            attempt.status = AuctionAttempt.Status.UNSOLD
            attempt.closed_at = timezone.now()
            attempt.save(update_fields=["status", "closed_at"])
            attempt.lot.status = AuctionLot.Status.AVAILABLE
            attempt.lot.save(update_fields=["status"])
            state.current_attempt = None
            state.featured_attempt = attempt
            state.timer_running = False
            state.timer_started_at = None
            state.timer_remaining_seconds = state.timer_duration_seconds
            record_audit(auction, actor, "player_unsold", "attempt", attempt.pk, after={"player": attempt.lot.player.full_name, "round": attempt.round.number})
            message = f"{attempt.lot.player.full_name} is Unsold and available for a later round."
            changed = True

        elif action == "return-player":
            _require_status(auction, Auction.Status.LIVE)
            _validate_expected_version(state, payload)
            attempt = state.current_attempt
            if not attempt or attempt.status != AuctionAttempt.Status.SELECTED:
                raise DomainError("Only a selected player with bidding not yet started can be returned to the pool.")
            if attempt.bids.exists():
                raise DomainError("A player with bid history cannot be returned. Use the audited bid correction flow.")
            attempt.status = AuctionAttempt.Status.CANCELLED
            attempt.closed_at = timezone.now()
            attempt.save(update_fields=["status", "closed_at"])
            attempt.lot.status = AuctionLot.Status.AVAILABLE
            attempt.lot.save(update_fields=["status"])
            state.current_attempt = None
            state.featured_attempt = attempt
            state.timer_running = False
            state.timer_started_at = None
            record_audit(auction, actor, "player_returned_to_pool", "attempt", attempt.pk, after={"player": attempt.lot.player.full_name})
            message = f"{attempt.lot.player.full_name} returned to the available pool."
            changed = True

        elif action == "undo-bid":
            _require_status(auction, Auction.Status.LIVE, Auction.Status.PAUSED)
            _validate_expected_version(state, payload)
            reason = str(payload.get("reason", "")).strip()
            if len(reason) < 4:
                raise DomainError("Enter a short reason for the audit trail (at least 4 characters).")
            attempt = state.current_attempt
            if not attempt or attempt.status != AuctionAttempt.Status.BIDDING:
                raise DomainError("There is no live bid to undo.", 409)
            latest = attempt.bids.order_by("-sequence_number").first()
            if not latest or latest.is_reversed:
                raise DomainError("There is no eligible bid to undo.", 409)
            latest.is_reversed = True
            latest.reversed_by = actor
            latest.reversed_at = timezone.now()
            latest.reversal_reason = reason[:240]
            latest.save(update_fields=["is_reversed", "reversed_by", "reversed_at", "reversal_reason"])
            record_audit(auction, actor, "bid_reversed", "bid", latest.pk, before={"team": latest.team.name, "amount": latest.amount}, after={"reversed": True}, reason=reason[:500])
            message = f"Last bid by {latest.team.name} at ₹{latest.amount:,} was reversed."
            changed = True

        elif action == "reverse-sale":
            _require_status(auction, Auction.Status.LIVE, Auction.Status.PAUSED)
            _validate_expected_version(state, payload)
            reason = str(payload.get("reason", "")).strip()
            if len(reason) < 8:
                raise DomainError("Enter a clear reversal reason (at least 8 characters).")
            if state.current_attempt_id:
                raise DomainError("Finish the current player before reversing a sale.", 409)
            try:
                sale = PlayerSale.objects.select_for_update().select_related("winning_team", "lot__player", "attempt").get(
                    pk=payload.get("sale_id"), auction=auction, status=PlayerSale.Status.CONFIRMED,
                )
            except (PlayerSale.DoesNotExist, ValueError, TypeError):
                raise DomainError("That sale is not eligible for reversal.", 404)
            latest_sale = PlayerSale.objects.filter(auction=auction, status=PlayerSale.Status.CONFIRMED).order_by("-confirmed_at", "-pk").first()
            if not latest_sale or latest_sale.pk != sale.pk:
                raise DomainError("Only the most recent confirmed sale can be reversed safely.", 409)
            if state.featured_attempt_id != sale.attempt_id:
                raise DomainError("Later auction activity exists. Reverse dependent actions first; this sale is not the current last action.", 409)
            if AuctionAttempt.objects.filter(lot__auction=auction, created_at__gt=sale.confirmed_at).exists():
                raise DomainError("A later player attempt exists. This sale cannot be reversed until that activity is resolved.", 409)
            team = Team.objects.select_for_update().get(pk=sale.winning_team_id)
            before = {"team_remaining": team.remaining_purse, "sale_status": sale.status}
            team.remaining_purse += sale.final_price
            if team.remaining_purse > team.initial_purse:
                raise DomainError("The purse reconciliation check failed; no changes were made.", 409)
            team.save(update_fields=["remaining_purse"])
            sale.status = PlayerSale.Status.REVERSED
            sale.reversed_by = actor
            sale.reversed_at = timezone.now()
            sale.reversal_reason = reason[:240]
            sale.save(update_fields=["status", "reversed_by", "reversed_at", "reversal_reason"])
            sale.attempt.status = AuctionAttempt.Status.CANCELLED
            sale.attempt.save(update_fields=["status"])
            sale.lot.status = AuctionLot.Status.AVAILABLE
            sale.lot.save(update_fields=["status"])
            state.featured_attempt = sale.attempt
            record_audit(auction, actor, "sale_reversed", "sale", sale.pk, before=before, after={"player": sale.lot.player.full_name, "team_remaining": team.remaining_purse, "sale_status": sale.status}, reason=reason[:500])
            message = f"Sale reversal recorded. {sale.lot.player.full_name} is back in the pool."
            changed = True

        elif action in {"timer-start", "timer-pause", "timer-reset", "timer-stop"}:
            if auction.status != Auction.Status.LIVE:
                raise DomainError("The timer can be controlled only while the auction is Live.", 409)
            if not state.current_attempt_id:
                raise DomainError("Select a player before controlling the timer.")
            _validate_expected_version(state, payload)
            now = timezone.now()
            if action == "timer-start":
                if state.timer_running:
                    raise DomainError("The timer is already running.", 409)
                if state.timer_remaining_seconds <= 0:
                    raise DomainError("Timer has expired. Reset it before starting again.")
                state.timer_running = True
                state.timer_started_at = now
                message = "Timer started. Expiry is a visual alert only."
            elif action == "timer-pause":
                if not state.timer_running:
                    raise DomainError("The timer is already stopped.", 409)
                state.timer_remaining_seconds = _timer_remaining(state, now)
                state.timer_running = False
                state.timer_started_at = None
                message = "Timer paused; remaining time saved."
            elif action == "timer-reset":
                duration = payload.get("duration_seconds", state.timer_duration_seconds)
                try:
                    duration = int(duration)
                except (TypeError, ValueError):
                    raise DomainError("Timer duration must be a whole number of seconds.")
                if duration < 10 or duration > 600:
                    raise DomainError("Timer duration must be between 10 and 600 seconds.")
                state.timer_duration_seconds = duration
                state.timer_remaining_seconds = duration
                state.timer_running = False
                state.timer_started_at = None
                message = f"Timer reset to {duration} seconds."
            else:
                state.timer_remaining_seconds = 0
                state.timer_running = False
                state.timer_started_at = None
                message = "Timer stopped. No automatic auction outcome was triggered."
            record_audit(auction, actor, action.replace("-", "_"), "timer", auction.pk, after={"remaining_seconds": state.timer_remaining_seconds, "running": state.timer_running})
            changed = True

        elif action == "complete":
            _require_status(auction, Auction.Status.LIVE, Auction.Status.PAUSED)
            if state.current_attempt_id:
                raise DomainError("Finish, return, or mark the current player Unsold before completing the auction.")
            before = auction.status
            auction.status = Auction.Status.COMPLETED
            auction.save(update_fields=["status", "updated_at"])
            active_round = _current_round(auction)
            if active_round:
                active_round.status = AuctionRound.Status.COMPLETED
                active_round.ended_at = timezone.now()
                active_round.save(update_fields=["status", "ended_at"])
            state.timer_running = False
            state.timer_started_at = None
            record_audit(auction, actor, "auction_completed", "auction", auction.pk, before={"status": before}, after={"status": auction.status})
            message = "Auction completed. Reports are available from the auction navigation."
            changed = True

        elif action == "archive":
            _require_status(auction, Auction.Status.COMPLETED)
            auction.status = Auction.Status.ARCHIVED
            auction.save(update_fields=["status", "updated_at"])
            record_audit(auction, actor, "auction_archived", "auction", auction.pk, before={"status": Auction.Status.COMPLETED}, after={"status": auction.status})
            message = "Auction archived."
            changed = True

        else:
            raise DomainError("Unknown auction action.", 404)

        if changed:
            version = _touch(state)
        elif version is None:
            version = state.version

    if changed:
        publish_update(auction_id, version)
    return {"message": message, "version": version, "changed": changed}


def _photo_url(player):
    try:
        return player.photo.url if player.photo else ""
    except (ValueError, OSError):
        return ""


def _lot_data(lot, include_contact=False):
    data = {
        "id": str(lot.pk),
        "player_id": str(lot.player_id),
        "name": lot.player.full_name,
        "photo": _photo_url(lot.player),
        "role": lot.player.get_playing_role_display(),
        "age": lot.player.age,
        "society": lot.player.society_or_building,
        "category": lot.category.name if lot.category_id else "Unassigned",
        "category_color": lot.category.color if lot.category_id else "#94a3b8",
        "base_price": lot.base_price,
        "status": lot.status,
    }
    if include_contact:
        data["mobile"] = lot.player.mobile
    return data


def _attempt_data(attempt, now=None):
    if not attempt:
        return None
    active_bid = _current_bid(attempt)
    last_recorded_bid = attempt.bids.order_by("-sequence_number").first()
    sale = getattr(attempt, "sale", None)
    status = attempt.status
    if sale and sale.status == PlayerSale.Status.REVERSED:
        status = "reversed"
    data = {
        "id": str(attempt.pk),
        "lot_id": str(attempt.lot_id),
        "player": _lot_data(attempt.lot),
        "round": attempt.round.number,
        "status": status,
        "base_price": attempt.base_price,
        "current_bid": active_bid.amount if active_bid else None,
        "next_bid": attempt.base_price if not active_bid else active_bid.amount + attempt.lot.auction.bid_increment,
        "highest_team_id": str(active_bid.team_id) if active_bid else None,
        "highest_team": active_bid.team.name if active_bid else "",
        "final_price": sale.final_price if sale and sale.status == PlayerSale.Status.CONFIRMED else attempt.final_price,
        "winning_team": sale.winning_team.name if sale and sale.status == PlayerSale.Status.CONFIRMED else (attempt.winning_team.name if attempt.winning_team_id else ""),
        "bid_count": attempt.bids.filter(is_reversed=False).count(),
        "latest_bid_reversed": bool(last_recorded_bid and last_recorded_bid.is_reversed),
        "timer_remaining": None,
    }
    if attempt.category_name:
        data["player"]["category"] = attempt.category_name
    return data


def _team_data(team, next_bid=None, highest_team_id=None):
    sales = PlayerSale.objects.filter(winning_team=team, status=PlayerSale.Status.CONFIRMED)
    spent = sales.aggregate(total=Sum("final_price"))["total"] or 0
    squad_count = sales.count() + _captain_count(team)
    return {
        "id": str(team.pk),
        "name": team.name,
        "captain_name": team.captain_name,
        "logo": team.logo.url if team.logo else "",
        "initial_purse": team.initial_purse,
        "remaining_purse": team.remaining_purse,
        "spent": spent,
        "squad_count": squad_count,
        "squad_limit": team.squad_limit,
        "is_active": team.is_active,
        "can_bid": bool(
            team.is_active and team.remaining_purse >= (next_bid or 0)
            and squad_count < team.squad_limit
            and str(team.pk) != str(highest_team_id)
        ),
    }


def _stats(auction):
    registrations = auction.registrations.all()
    lots = auction.lots.all()
    sold = PlayerSale.objects.filter(auction=auction, status=PlayerSale.Status.CONFIRMED).count()
    available = lots.filter(status=AuctionLot.Status.AVAILABLE)
    unsold_count = unsold_lots_for_auction(auction).count()
    pool_count = lots.exclude(status=AuctionLot.Status.WITHDRAWN).count()
    yet_to_auction = available.count() - unsold_count
    return {
        "registered": registrations.count(),
        "approved": registrations.filter(status=PlayerRegistration.Status.APPROVED).count(),
        "pool": pool_count,
        "sold": sold,
        "unsold": unsold_count,
        "yet_to_auction": max(0, yet_to_auction),
        "total_spend": PlayerSale.objects.filter(auction=auction, status=PlayerSale.Status.CONFIRMED).aggregate(total=Sum("final_price"))["total"] or 0,
    }


def build_admin_snapshot(auction):
    auction = Auction.objects.select_related("created_by").get(pk=auction.pk)
    state, _ = AuctionState.objects.get_or_create(auction=auction)
    state = AuctionState.objects.select_related("current_attempt__lot__player", "current_attempt__lot__category", "current_attempt__round", "featured_attempt__lot__player", "featured_attempt__lot__category", "featured_attempt__round").get(pk=state.pk)
    attempt = state.current_attempt or state.featured_attempt
    attempt_data = _attempt_data(attempt)
    if attempt_data:
        attempt_data["timer_remaining"] = _timer_remaining(state)
    current = _attempt_data(state.current_attempt)
    if current:
        current["timer_remaining"] = _timer_remaining(state)
    current_bid = _current_bid(state.current_attempt) if state.current_attempt else None
    highest_id = current_bid.team_id if current_bid else None
    next_bid = current["next_bid"] if current else 0
    teams = [_team_data(team, next_bid=next_bid, highest_team_id=highest_id) for team in auction.teams.all()]

    bids = []
    if state.current_attempt_id:
        for bid in state.current_attempt.bids.select_related("team", "created_by").order_by("sequence_number"):
            bids.append({
                "id": str(bid.pk), "team_id": str(bid.team_id), "team": bid.team.name,
                "amount": bid.amount, "sequence": bid.sequence_number,
                "created_at": timezone.localtime(bid.created_at).isoformat(), "reversed": bid.is_reversed,
            })

    recent_sales = []
    for sale in PlayerSale.objects.filter(auction=auction).select_related("lot__player", "lot__category", "winning_team", "attempt__round").order_by("-confirmed_at")[:8]:
        if sale.status == PlayerSale.Status.CONFIRMED:
            recent_sales.append({
                "id": str(sale.pk), "player": sale.lot.player.full_name,
                "role": sale.lot.player.get_playing_role_display(),
                "category": sale.lot.category.name if sale.lot.category_id else "—",
                "team": sale.winning_team.name, "team_id": str(sale.winning_team_id),
                "price": sale.final_price, "round": sale.attempt.round.number,
                "confirmed_at": timezone.localtime(sale.confirmed_at).isoformat(),
            })

    unsold_query = unsold_lots_for_auction(auction).select_related("player", "category").annotate(
        latest_attempt_round=Subquery(_latest_attempt_query().values("round__number")[:1]),
        rounds_attempted=Count("attempts", distinct=True),
    )
    unsold_players = []
    for lot in unsold_query:
        item = _lot_data(lot, include_contact=True)
        item["rounds_attempted"] = lot.rounds_attempted
        item["last_round"] = lot.latest_attempt_round
        unsold_players.append(item)

    available_query = available_lots_for_auction(auction).select_related("player", "category", "registration").order_by("player__full_name")
    available_total = available_query.count()
    available_players = []
    for lot in available_query[:25]:
        item = _lot_data(lot, include_contact=True)
        item["has_prior_attempt"] = bool(lot.latest_attempt_status)
        item["last_attempt_status"] = lot.latest_attempt_status or ""
        item["registration_id"] = str(lot.registration_id)
        available_players.append(item)

    round_obj = _current_round(auction)
    return {
        "auction": {
            "id": str(auction.pk), "name": auction.name, "league_name": auction.league_name,
            "venue": auction.venue, "scheduled_at": timezone.localtime(auction.scheduled_at, timezone.get_fixed_timezone(0)).isoformat() if auction.scheduled_at else None,
            "time_zone": auction.time_zone, "status": auction.status,
            "status_label": auction.get_status_display(), "initial_purse": auction.initial_purse,
            "default_base_price": auction.default_base_price, "bid_increment": auction.bid_increment,
            "default_squad_limit": auction.default_squad_limit,
            "display_url": "", "display_token": auction.display_token,
        },
        "version": state.version,
        "state": {
            "current_attempt_id": str(state.current_attempt_id) if state.current_attempt_id else None,
            "current": current,
            "featured": attempt_data,
            "timer_running": state.timer_running,
            "timer_duration": state.timer_duration_seconds,
            "timer_remaining": _timer_remaining(state),
            "timer_started_at": state.timer_started_at.isoformat() if state.timer_started_at else None,
        },
        "round": {"number": round_obj.number, "name": round_obj.name} if round_obj else None,
        "teams": teams,
        "bids": bids,
        "available_players": available_players,
        "available_total": available_total,
        "available_has_more": available_total > len(available_players),
        "categories": [{"name": category.name, "color": category.color} for category in auction.categories.filter(is_active=True)],
        "unsold_players": unsold_players,
        "recent_sales": recent_sales,
        "stats": _stats(auction),
    }


def build_public_snapshot(auction):
    """Fields safe for the projector; deliberately excludes phone/admin data."""
    auction = Auction.objects.get(pk=auction.pk)
    state, _ = AuctionState.objects.get_or_create(auction=auction)
    state = AuctionState.objects.select_related("current_attempt__lot__player", "current_attempt__lot__category", "current_attempt__round", "featured_attempt__lot__player", "featured_attempt__lot__category", "featured_attempt__round").get(pk=state.pk)
    attempt = state.current_attempt or state.featured_attempt
    featured = _attempt_data(attempt)
    current = _attempt_data(state.current_attempt)
    if featured:
        featured["timer_remaining"] = _timer_remaining(state)
    if current:
        current["timer_remaining"] = _timer_remaining(state)
    latest_bid = _current_bid(state.current_attempt) if state.current_attempt else None
    highest_id = latest_bid.team_id if latest_bid else None
    next_bid = current["next_bid"] if current else 0
    teams = []
    for team in auction.teams.all():
        public_team = _team_data(team, next_bid=next_bid, highest_team_id=highest_id)
        # The public projector needs the purse/squad board, not operator-only contact or bid eligibility data.
        public_team.pop("captain_name", None)
        public_team.pop("can_bid", None)
        public_team.pop("is_active", None)
        teams.append(public_team)
    latest_sales = []
    for sale in PlayerSale.objects.filter(auction=auction, status=PlayerSale.Status.CONFIRMED).select_related("lot__player", "lot__category", "winning_team", "attempt__round").order_by("-confirmed_at")[:6]:
        latest_sales.append({
            "player": sale.lot.player.full_name, "photo": _photo_url(sale.lot.player),
            "team": sale.winning_team.name, "team_id": str(sale.winning_team_id),
            "price": sale.final_price, "category": sale.lot.category.name if sale.lot.category_id else "—",
            "role": sale.lot.player.get_playing_role_display(), "round": sale.attempt.round.number,
        })
    round_obj = _current_round(auction)
    return {
        "auction": {
            "id": str(auction.pk), "name": auction.name, "league_name": auction.league_name,
            "venue": auction.venue, "status": auction.status,
            "status_label": auction.get_status_display(), "time_zone": auction.time_zone,
            "bid_increment": auction.bid_increment,
        },
        "version": state.version,
        "state": {
            "current": current, "featured": featured,
            "timer_running": state.timer_running,
            "timer_duration": state.timer_duration_seconds,
            "timer_remaining": _timer_remaining(state),
            "timer_started_at": state.timer_started_at.isoformat() if state.timer_started_at else None,
        },
        "round": {"number": round_obj.number, "name": round_obj.name} if round_obj else None,
        "teams": teams,
        "recent_sales": latest_sales,
        "stats": _stats(auction),
    }
