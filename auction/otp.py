"""OTP service boundary: local console OTP or Twilio Verify in production."""
import base64
import hashlib
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from .models import OTPChallenge


class OTPError(Exception):
    pass


def normalize_indian_mobile(raw):
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) != 10 or digits[0] not in "6789":
        raise OTPError("Enter a valid 10-digit Indian mobile number.")
    return "+91" + digits


def _ip_fingerprint(ip):
    return hashlib.sha256((settings.SECRET_KEY + ":" + (ip or "unknown")).encode("utf-8")).hexdigest()


def _twilio_request(endpoint, data):
    account = settings.OTP_TWILIO_ACCOUNT_SID
    auth_token = settings.OTP_TWILIO_AUTH_TOKEN
    service_sid = settings.OTP_TWILIO_VERIFY_SERVICE_SID
    if not (account and auth_token and service_sid):
        raise OTPError("SMS verification is not configured. Ask the organizer to configure the SMS provider.")
    url = f"https://verify.twilio.com/v2/Services/{service_sid}/{endpoint}"
    encoded = urllib.parse.urlencode(data).encode("utf-8")
    auth = base64.b64encode(f"{account}:{auth_token}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        url, data=encoded, headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            body = response.read(1024 * 64).decode("utf-8")
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(1024).decode("utf-8")
        except Exception:
            pass
        # Do not expose provider response bodies or configuration details to players.
        raise OTPError("The verification message could not be sent. Please wait a minute and try again.") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise OTPError("The verification service is temporarily unavailable. Please try again shortly.") from exc


def request_otp(raw_phone, ip_address):
    if settings.OTP_MODE == "console" and not settings.DEBUG:
        raise PermissionDenied("Development OTP mode cannot be used in production.")
    phone = normalize_indian_mobile(raw_phone)
    now = timezone.now()
    fingerprint = _ip_fingerprint(ip_address)
    minute_ago = now - timedelta(seconds=60)
    hour_ago = now - timedelta(hours=1)
    if OTPChallenge.objects.filter(phone=phone, created_at__gte=minute_ago).exists():
        raise OTPError("A code was sent recently. Wait 60 seconds before requesting another.")
    if OTPChallenge.objects.filter(phone=phone, created_at__gte=hour_ago).count() >= 3:
        raise OTPError("Too many requests for this number. Try again in an hour.")
    if OTPChallenge.objects.filter(ip_fingerprint=fingerprint, created_at__gte=hour_ago).count() >= 10:
        raise OTPError("Too many verification requests from this network. Try again later.")

    code = f"{secrets.randbelow(1_000_000):06d}"
    provider = settings.OTP_MODE
    provider_sid = ""
    code_hash = ""
    if provider == "console":
        code_hash = make_password(code)
    elif provider == "twilio":
        response = _twilio_request("Verifications", {"To": phone, "Channel": "sms"})
        provider_sid = response.get("sid", "")
        if response.get("status") not in {"pending", "approved"}:
            raise OTPError("The verification message could not be sent. Please try again.")
    else:
        raise OTPError("The configured OTP mode is not supported.")

    challenge = OTPChallenge.objects.create(
        phone=phone,
        code_hash=code_hash,
        provider=provider,
        provider_sid=provider_sid,
        ip_fingerprint=fingerprint,
        expires_at=now + timedelta(seconds=settings.OTP_EXPIRY_SECONDS),
    )
    if provider == "console":
        # Local-only developer convenience. It is not stored or returned in production.
        print(f"[DEV OTP] {phone}: {code} (challenge {challenge.pk})")
        return phone, code
    return phone, None


def verify_otp(raw_phone, raw_code):
    phone = normalize_indian_mobile(raw_phone)
    code = str(raw_code or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        raise OTPError("Enter the six-digit verification code.")
    challenge = OTPChallenge.objects.filter(phone=phone, consumed_at__isnull=True).order_by("-created_at").first()
    if not challenge:
        raise OTPError("Request a new verification code and try again.")
    if challenge.expires_at <= timezone.now():
        raise OTPError("That code has expired. Request a new one.")
    if challenge.attempts >= 5:
        raise OTPError("Too many incorrect attempts. Request a new code.")

    challenge.attempts += 1
    valid = False
    if challenge.provider == "console":
        valid = bool(challenge.code_hash and check_password(code, challenge.code_hash))
    elif challenge.provider == "twilio":
        response = _twilio_request("VerificationCheck", {"To": phone, "Code": code})
        valid = response.get("status") == "approved"
    if not valid:
        challenge.save(update_fields=["attempts"])
        raise OTPError("The code is incorrect or expired. Check it and try again.")

    now = timezone.now()
    challenge.verified_at = now
    challenge.consumed_at = now
    challenge.save(update_fields=["attempts", "verified_at", "consumed_at"])
    return phone
