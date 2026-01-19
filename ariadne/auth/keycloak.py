from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import time

import httpx
import jwt

from ..settings import settings


@dataclass(frozen=True)
class AuthContext:
    username: str
    email: str
    groups: list[str]
    claims: dict[str, Any]


class KeycloakOIDC:
    def __init__(self, jwks_url: str, issuer: str, client_id: str) -> None:
        self._jwks_url = jwks_url
        self._issuer = issuer
        self._client_id = client_id
        self._jwks: dict[str, Any] | None = None
        self._jwks_fetched_at: float = 0.0
        self._jwks_ttl_sec = 300.0

    def verify(self, token: str) -> dict[str, Any]:
        if not token:
            raise ValueError("missing token")
        jwks = self._get_jwks()
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise ValueError("token missing kid")
        key = None
        for candidate in jwks.get("keys", []) if isinstance(jwks, dict) else []:
            if isinstance(candidate, dict) and candidate.get("kid") == kid:
                key = candidate
                break
        if not key:
            self._jwks = None
            jwks = self._get_jwks(force=True)
            for candidate in jwks.get("keys", []) if isinstance(jwks, dict) else []:
                if isinstance(candidate, dict) and candidate.get("kid") == kid:
                    key = candidate
                    break
        if not key:
            raise ValueError("token kid not found")

        claims = jwt.decode(
            token,
            key=jwt.algorithms.RSAAlgorithm.from_jwk(key),
            algorithms=["RS256"],
            options={"verify_aud": False},
            issuer=self._issuer,
        )

        azp = claims.get("azp")
        aud = claims.get("aud")
        aud_list: list[str] = []
        if isinstance(aud, str):
            aud_list = [aud]
        elif isinstance(aud, list):
            aud_list = [a for a in aud if isinstance(a, str)]
        if azp != self._client_id and self._client_id not in aud_list:
            raise ValueError("token not issued for expected client")

        return claims

    def _get_jwks(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        if not force and self._jwks and now - self._jwks_fetched_at < self._jwks_ttl_sec:
            return self._jwks
        with httpx.Client(timeout=5.0) as client:
            resp = client.get(self._jwks_url)
            resp.raise_for_status()
            payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("jwks payload invalid")
        self._jwks = payload
        self._jwks_fetched_at = now
        return payload


class Authenticator:
    def __init__(self) -> None:
        self._oidc = KeycloakOIDC(settings.keycloak_jwks_url, settings.keycloak_issuer, settings.keycloak_client_id)

    @staticmethod
    def _normalize_groups(groups: Any) -> list[str]:
        if not isinstance(groups, list):
            return []
        cleaned: list[str] = []
        for name in groups:
            if not isinstance(name, str):
                continue
            cleaned.append(name.lstrip("/"))
        return [name for name in cleaned if name]

    def authenticate(self, token: str) -> AuthContext:
        claims = self._oidc.verify(token)
        username = claims.get("preferred_username") or ""
        email = claims.get("email") or ""
        groups = self._normalize_groups(claims.get("groups"))
        return AuthContext(username=username, email=email, groups=groups, claims=claims)


authenticator = Authenticator()
