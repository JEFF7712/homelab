"""Verify the Cloudflare Access JWT on requests that reach the MCP over HTTP.

Access already blocks anyone but the owner at Cloudflare's edge; this check
makes the pod refuse a request that did not pass Access, even from inside
the cluster. RS256 verification is done with the standard library:
modular exponentiation and an exact comparison against the expected
PKCS#1 v1.5 encoding, never a parse of the decrypted block.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.request
from collections.abc import Callable
from typing import Any

# DER DigestInfo prefix for SHA-256 (RFC 8017, section 9.2, note 1).
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
LEEWAY = 60
KEY_REFRESH = 3600
MISSING_KEY_RETRY = 60


class AccessDenied(Exception):
    pass


def b64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def verify_rs256(signing_input: bytes, signature: bytes, n: int, e: int) -> bool:
    size = (n.bit_length() + 7) // 8
    digest_info = SHA256_PREFIX + hashlib.sha256(signing_input).digest()
    if len(signature) != size or size < len(digest_info) + 11:
        return False
    value = int.from_bytes(signature, "big")
    if value >= n:
        return False
    encoded = pow(value, e, n).to_bytes(size, "big")
    padding = b"\xff" * (size - len(digest_info) - 3)
    expected = b"\x00\x01" + padding + b"\x00" + digest_info
    return hmac.compare_digest(encoded, expected)


def fetch_keys(team_domain: str) -> dict[str, tuple[int, int]]:
    url = f"https://{team_domain}/cdn-cgi/access/certs"
    with urllib.request.urlopen(url, timeout=10) as response:
        document = json.load(response)
    return {
        key["kid"]: (
            int.from_bytes(b64url(key["n"]), "big"),
            int.from_bytes(b64url(key["e"]), "big"),
        )
        for key in document.get("keys", [])
        if key.get("kty") == "RSA"
    }


class AccessVerifier:
    def __init__(
        self,
        team_domain: str,
        emails: set[str],
        audience: str | None = None,
        fetch: Callable[[str], dict[str, tuple[int, int]]] = fetch_keys,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not team_domain or not emails:
            raise ValueError("Access verification needs a team domain and emails")
        self.team_domain = team_domain
        self.issuer = f"https://{team_domain}"
        self.emails = {email.lower() for email in emails}
        self.audience = audience
        self.fetch = fetch
        self.clock = clock
        self.keys: dict[str, tuple[int, int]] = {}
        self.fetched_at = float("-inf")

    def key(self, kid: str) -> tuple[int, int]:
        now = self.clock()
        stale = now - self.fetched_at > KEY_REFRESH
        retry = kid not in self.keys and now - self.fetched_at > MISSING_KEY_RETRY
        if stale or retry:
            self.keys = self.fetch(self.team_domain)
            self.fetched_at = now
        if kid not in self.keys:
            raise AccessDenied("token signed by an unknown key")
        return self.keys[kid]

    def verify(self, token: str | None) -> dict[str, Any]:
        """Return the claims of a valid owner token or raise AccessDenied."""
        if not token:
            raise AccessDenied("no Cloudflare Access token")
        parts = token.split(".")
        if len(parts) != 3:
            raise AccessDenied("malformed token")
        try:
            header = json.loads(b64url(parts[0]))
            claims = json.loads(b64url(parts[1]))
            signature = b64url(parts[2])
        except ValueError:
            raise AccessDenied("malformed token") from None
        if header.get("alg") != "RS256":
            raise AccessDenied("unexpected token algorithm")
        n, e = self.key(str(header.get("kid")))
        if not verify_rs256(f"{parts[0]}.{parts[1]}".encode(), signature, n, e):
            raise AccessDenied("bad token signature")
        now = self.clock()
        if claims.get("iss") != self.issuer:
            raise AccessDenied("token from another Access team")
        if (
            not isinstance(claims.get("exp"), int | float)
            or claims["exp"] < now - LEEWAY
        ):
            raise AccessDenied("token expired")
        if claims.get("nbf", 0) > now + LEEWAY:
            raise AccessDenied("token not yet valid")
        if self.audience:
            audiences = claims.get("aud")
            audiences = audiences if isinstance(audiences, list) else [audiences]
            if self.audience not in audiences:
                raise AccessDenied("token for another Access application")
        email = str(claims.get("email") or "").lower()
        if email not in self.emails:
            raise AccessDenied("identity not allowed")
        return claims
