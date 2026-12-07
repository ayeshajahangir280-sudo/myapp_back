import logging
import time

from django.conf import settings
from google.auth.transport import requests as g_requests
from google.oauth2 import id_token
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed

from .models import Patient

log = logging.getLogger(__name__)


class _CachedRequest:
    """Wraps google-auth's HTTP transport and caches successful GETs (Google's public signing certificates).

    Without this, every API call re-downloaded the certificates from Google, which is slow and fails on a
    bad network. Google rotates them rarely, so one hour is safe.
    """

    def __init__(self, inner, ttl=3600):
        self._inner, self._ttl, self._cache = inner, ttl, {}

    def __call__(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
        if method.upper() == "GET":
            hit = self._cache.get(url)
            if hit and time.monotonic() - hit[0] < self._ttl:
                return hit[1]
        response = self._inner(url, method=method, body=body, headers=headers, timeout=timeout, **kwargs)
        if method.upper() == "GET" and getattr(response, "status", None) == 200:
            self._cache[url] = (time.monotonic(), response)
        return response


_request = _CachedRequest(g_requests.Request())


def verify_token(token: str) -> dict:
    """Return decoded Firebase ID-token claims or raise AuthenticationFailed."""
    if settings.AUTH_TEST_MODE and token.startswith("test:"):
        _, uid, email, verified = token.split(":", 3)
        return {"uid": uid, "email": email, "email_verified": verified == "1", "name": ""}
    try:
        claims = id_token.verify_firebase_token(token, _request, audience=settings.FIREBASE_PROJECT_ID)
    except Exception as exc:  # bad signature, expired, wrong audience, cert fetch failure
        log.info("Firebase token rejected: %s", exc)
        raise AuthenticationFailed("Invalid or expired authentication token.")
    if not claims:
        raise AuthenticationFailed("Invalid or expired authentication token.")
    claims["uid"] = claims.get("user_id") or claims.get("sub")
    return claims


class FirebaseAuthentication(BaseAuthentication):
    """`Authorization: Bearer <Firebase ID token>`. Creates/updates the Patient row on first use."""

    keyword = b"bearer"

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts:
            return None
        if parts[0].lower() != self.keyword or len(parts) != 2:
            raise AuthenticationFailed("Malformed Authorization header.")
        claims = verify_token(parts[1].decode())
        uid, email = claims.get("uid"), (claims.get("email") or "").lower()
        if not uid or not email:
            raise AuthenticationFailed("Token has no email identity.")
        patient, _ = Patient.objects.get_or_create(
            uid=uid, defaults={"email": email, "full_name": claims.get("name", "")}
        )
        verified = bool(claims.get("email_verified"))
        if patient.email != email or patient.email_verified != verified:
            patient.email, patient.email_verified = email, verified
            patient.save(update_fields=["email", "email_verified"])
        return patient, claims

    def authenticate_header(self, request):
        return "Bearer"
