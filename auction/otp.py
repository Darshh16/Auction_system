
"""OTP service boundary: local console OTP or Brevo email OTP."""

import hashlib
import json
import re
import secrets
import urllib.error
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.utils import timezone

from .models import OTPChallenge


class OTPError(Exception):
    pass


def normalize_email(raw_email):
    email = str(raw_email or "").strip().lower()

    try:
        validate_email(email)
    except ValidationError as exc:
        raise OTPError("Enter a valid email address.") from exc

    return email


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
    value = settings.SECRET_KEY + ":" + (ip or "unknown")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _brevo_request(email, code):
    api_key = settings.OTP_BREVO_API_KEY
    sender_email = settings.OTP_EMAIL_SENDER
    sender_name = settings.OTP_EMAIL_SENDER_NAME

    if not (api_key and sender_email):
        raise OTPError(
            "Email verification is not configured. "
            "Please contact the organizer."
        )

    url = "https://api.brevo.com/v3/smtp/email"

    payload = {
        "sender": {
            "name": sender_name,
            "email": sender_email,
        },
        "to": [{"email": email}],
        "subject": "Your Cricket Auction Verification Code",
        "textContent": (
            f"Your verification code is {code}. "
            "It expires in 5 minutes. "
            "Do not share this code with anyone."
        ),
        "htmlContent": (
            "<div style='font-family:Arial,sans-serif;'>"
            "<h2>Cricket Auction Verification</h2>"
            "<p>Your verification code is:</p>"
            f"<h1 style='letter-spacing:5px;'>{code}</h1>"
            "<p>This code expires in 5 minutes.</p>"
            "<p>Please do not share this code with anyone.</p>"
            "</div>"
        ),
    }

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "accept": "application/json",
            "api-key": api_key,
            "content-type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read(65536).decode("utf-8"))

    except urllib.error.HTTPError as exc:
        raise OTPError(
            "The verification email could not be sent. "
            "Please try again shortly."
        ) from exc

    except (
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
    ) as exc:
        raise OTPError(
            "The email verification service is temporarily unavailable. "
            "Please try again."
        ) from exc


def request_otp(raw_email, ip_address):
    if settings.OTP_MODE == "console" and not settings.DEBUG:
        raise PermissionDenied(
            "Development OTP mode cannot be used in production."
        )

    email = normalize_email(raw_email)

    now = timezone.now()
    fingerprint = _ip_fingerprint(ip_address)

    minute_ago = now - timedelta(seconds=60)
    hour_ago = now - timedelta(hours=1)

    if OTPChallenge.objects.filter(
        email=email,
        created_at__gte=minute_ago,
    ).exists():
        raise OTPError(
            "A code was sent recently. "
            "Wait 60 seconds before requesting another."
        )

    if OTPChallenge.objects.filter(
        email=email,
        created_at__gte=hour_ago,
    ).count() >= 3:
        raise OTPError(
            "Too many requests for this email. "
            "Try again in an hour."
        )

    if OTPChallenge.objects.filter(
        ip_fingerprint=fingerprint,
        created_at__gte=hour_ago,
    ).count() >= 10:
        raise OTPError(
            "Too many verification requests from this network. "
            "Try again later."
        )

    code = f"{secrets.randbelow(1_000_000):06d}"
    provider = settings.OTP_MODE

    if provider not in {"console", "brevo"}:
        raise OTPError("The configured OTP mode is not supported.")

    code_hash = make_password(code)

    if provider == "brevo":
        _brevo_request(email, code)

    challenge = OTPChallenge.objects.create(
        email=email,
        code_hash=code_hash,
        provider=provider,
        ip_fingerprint=fingerprint,
        expires_at=now + timedelta(
            seconds=settings.OTP_EXPIRY_SECONDS
        ),
    )

    if provider == "console":
        print(
            f"[DEV OTP] {email}: {code} "
            f"(challenge {challenge.pk})"
        )
        return email, code

    return email, None


def verify_otp(raw_email, raw_code):
    email = normalize_email(raw_email)
    code = str(raw_code or "").strip()

    if not re.fullmatch(r"\d{6}", code):
        raise OTPError("Enter the six-digit verification code.")

    challenge = (
        OTPChallenge.objects
        .filter(email=email, consumed_at__isnull=True)
        .order_by("-created_at")
        .first()
    )

    if not challenge:
        raise OTPError(
            "Request a new verification code and try again."
        )

    if challenge.expires_at <= timezone.now():
        raise OTPError(
            "That code has expired. Request a new one."
        )

    if challenge.attempts >= 5:
        raise OTPError(
            "Too many incorrect attempts. Request a new code."
        )

    challenge.attempts += 1

    valid = (
        challenge.provider in {"console", "brevo"}
        and bool(
            challenge.code_hash
            and check_password(code, challenge.code_hash)
        )
    )

    if not valid:
        challenge.save(update_fields=["attempts"])
        raise OTPError(
            "The code is incorrect or expired. "
            "Check it and try again."
        )

    now = timezone.now()

    challenge.verified_at = now
    challenge.consumed_at = now

    challenge.save(
        update_fields=[
            "attempts",
            "verified_at",
            "consumed_at",
        ]
    )

    return email
