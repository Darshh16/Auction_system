import json
import secrets
from datetime import timedelta
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from .forms import PlayerProfileForm
from .models import Auction, AuctionState, PlayerProfile, PlayerRegistration
from .otp import OTPError, request_otp, verify_otp
from .services import DomainError, available_lots_for_auction, _lot_data, build_admin_snapshot, build_public_snapshot, execute_action, record_audit


def _json_body(request):
    if len(request.body) > 1_000_000:
        raise ValueError("Request is too large.")
    if not request.body:
        return {}
    try:
        payload = json.loads(request.body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected a JSON object.")
        return payload
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("Invalid JSON request.")


def _staff_json(request):
    if not request.user.is_authenticated:
        return JsonResponse({"ok": False, "error": "Sign in to continue."}, status=401)
    if not request.user.is_staff:
        return JsonResponse({"ok": False, "error": "You do not have permission to operate this auction."}, status=403)
    return None


def _masked_phone(phone):
    return f"+91 ••••••{phone[-4:]}"


@login_required
@require_GET
def console_snapshot_api(request, auction_id):
    denied = _staff_json(request)
    if denied:
        return denied
    auction = get_object_or_404(Auction, pk=auction_id)
    data = build_admin_snapshot(auction)
    data["auction"]["display_url"] = request.build_absolute_uri(f"/display/{auction.pk}/{auction.display_token}/")
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_GET
def console_players_api(request, auction_id):
    denied = _staff_json(request)
    if denied:
        return denied
    auction = get_object_or_404(Auction, pk=auction_id)
    players = available_lots_for_auction(auction).select_related("player", "category", "registration").order_by("player__full_name")
    query = request.GET.get("q", "").strip()[:100]
    category = request.GET.get("category", "").strip()[:60]
    if query:
        players = players.filter(Q(player__full_name__icontains=query) | Q(player__mobile__icontains=query) | Q(category__name__icontains=query))
    if category:
        players = players.filter(category__name=category)
    page_obj = Paginator(players, 25).get_page(request.GET.get("page"))
    result = []
    for lot in page_obj.object_list:
        item = _lot_data(lot, include_contact=True)
        item["has_prior_attempt"] = bool(lot.latest_attempt_status)
        item["registration_id"] = str(lot.registration_id)
        result.append(item)
    response = JsonResponse({
        "players": result,
        "page": page_obj.number,
        "pages": page_obj.paginator.num_pages,
        "total": page_obj.paginator.count,
        "has_next": page_obj.has_next(),
        "has_previous": page_obj.has_previous(),
        "categories": [{"name": item.name, "color": item.color} for item in auction.categories.filter(is_active=True)],
    })
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_POST
def auction_action_api(request, auction_id):
    denied = _staff_json(request)
    if denied:
        return denied
    try:
        payload = _json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    action = str(payload.get("action", "")).strip()
    auction = get_object_or_404(Auction, pk=auction_id)
    try:
        result = execute_action(auction.pk, request.user, action, payload)
    except DomainError as exc:
        response = JsonResponse({"ok": False, "error": exc.message, "conflict": exc.status == 409}, status=exc.status)
        response["Cache-Control"] = "no-store"
        return response
    data = build_admin_snapshot(auction)
    data["auction"]["display_url"] = request.build_absolute_uri(f"/display/{auction.pk}/{auction.display_token}/")
    data.update({"ok": True, "message": result["message"], "changed": result["changed"]})
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response


@require_GET
def public_snapshot_api(request, auction_id, token):
    auction = get_object_or_404(Auction, pk=auction_id)
    if not secrets.compare_digest(auction.display_token, str(token or "")):
        return JsonResponse({"ok": False, "error": "Display link is invalid."}, status=404)
    response = JsonResponse(build_public_snapshot(auction))
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@require_POST
def registration_request_otp_api(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    if auction.status != Auction.Status.REGISTRATION_OPEN:
        return JsonResponse({"ok": False, "error": "Registration is currently closed. Please contact the league organizer."}, status=403)
    try:
        payload = _json_body(request)
        phone, dev_code = request_otp(payload.get("mobile"), request.META.get("REMOTE_ADDR", ""))
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    except OTPError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=429)
    except Exception as exc:
        from django.core.exceptions import PermissionDenied
        if isinstance(exc, PermissionDenied):
            return JsonResponse({"ok": False, "error": "Development OTP is not allowed in this environment."}, status=403)
        raise
    request.session.pop("verified_mobile", None)
    request.session.pop("verified_mobile_until", None)
    response_data = {"ok": True, "message": "Verification code sent. It expires in a few minutes.", "masked_mobile": _masked_phone(phone)}
    if dev_code is not None:
        response_data["dev_code"] = dev_code
        response_data["dev_mode"] = True
    return JsonResponse(response_data)


@require_POST
def registration_verify_otp_api(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    if auction.status != Auction.Status.REGISTRATION_OPEN:
        return JsonResponse({"ok": False, "error": "Registration is currently closed."}, status=403)
    try:
        payload = _json_body(request)
        phone = verify_otp(payload.get("mobile"), payload.get("code"))
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    except OTPError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    request.session["verified_mobile"] = phone
    request.session["verified_mobile_until"] = int((timezone.now() + timedelta(minutes=15)).timestamp())
    return JsonResponse({"ok": True, "message": "Mobile verified. Complete the player profile.", "masked_mobile": _masked_phone(phone)})


@require_POST
def registration_submit_api(request, auction_id):
    auction = get_object_or_404(Auction, pk=auction_id)
    if auction.status != Auction.Status.REGISTRATION_OPEN:
        return JsonResponse({"ok": False, "error": "Registration is currently closed."}, status=403)
    phone = request.session.get("verified_mobile", "")
    verified_until = request.session.get("verified_mobile_until", 0)
    if not phone or int(verified_until or 0) < int(timezone.now().timestamp()):
        request.session.pop("verified_mobile", None)
        request.session.pop("verified_mobile_until", None)
        return JsonResponse({"ok": False, "error": "Verify your mobile number again before submitting."}, status=403)
    existing = PlayerProfile.objects.filter(mobile=phone).first()
    if existing and PlayerRegistration.objects.filter(auction=auction, player=existing).exists():
        return JsonResponse({"ok": False, "error": "A registration for this verified mobile already exists for this auction. Contact the organizer if you need help."}, status=409)
    form = PlayerProfileForm(request.POST, request.FILES, instance=existing)
    if not form.is_valid():
        errors = {field: [str(err) for err in errs] for field, errs in form.errors.items()}
        return JsonResponse({"ok": False, "error": "Please check the highlighted profile details.", "errors": errors}, status=400)
    try:
        with transaction.atomic():
            player = form.save(commit=False)
            player.mobile = phone
            if not player.mobile_verified_at:
                player.mobile_verified_at = timezone.now()
            player.full_clean(exclude=["mobile"])
            player.save()
            registration = PlayerRegistration.objects.create(auction=auction, player=player)
            record_audit(auction, None, "player_registered", "registration", registration.pk, after={"player": player.full_name, "status": registration.status})
    except IntegrityError:
        return JsonResponse({"ok": False, "error": "This registration could not be saved, possibly because the mobile was already submitted. Contact the organizer."}, status=409)
    request.session.pop("verified_mobile", None)
    request.session.pop("verified_mobile_until", None)
    return JsonResponse({"ok": True, "message": "Your profile has been submitted for organizer approval.", "player_name": player.full_name}, status=201)
