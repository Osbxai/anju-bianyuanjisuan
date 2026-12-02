"""OIDC authorization-code login with PKCE, nonce and explicit subject admission."""

import json
import os
import secrets
import threading
import time
import urllib.request

from device_agent.device_service import ServiceError


class SingleSignOn:
    def __init__(self):
        self.pending = {}
        self.lock = threading.Lock()

    def metadata(self):
        issuer = os.environ.get("OIDC_ISSUER", "").rstrip("/")
        if not issuer.startswith("https://"):
            raise ServiceError("SSO_NOT_CONFIGURED", "Configure an HTTPS OIDC issuer", 503)
        with urllib.request.urlopen(issuer + "/.well-known/openid-configuration", timeout=10) as r:
            data = json.load(r)
        if data.get("issuer") != issuer:
            raise ServiceError("SSO_ISSUER_MISMATCH", "Issuer mismatch", 503)
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not data.get(key, "").startswith("https://"):
                raise ServiceError("SSO_INVALID_METADATA", "HTTPS endpoints required", 503)
        return data

    def begin(self, redirect):
        from authlib.integrations.requests_client import OAuth2Session

        metadata = self.metadata()
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        client = OAuth2Session(
            os.environ["OIDC_CLIENT_ID"],
            redirect_uri=redirect,
            scope="openid profile",
            code_challenge_method="S256",
        )
        url, state = client.create_authorization_url(
            metadata["authorization_endpoint"], nonce=nonce, code_verifier=verifier
        )
        with self.lock:
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if now - v[0] < 300}
            if len(self.pending) >= 100:
                raise ServiceError("SSO_BUSY", "Too many pending logins", 429)
            self.pending[state] = (now, nonce, verifier, redirect, metadata)
        return url, state

    def complete(self, state, code, browser_state):
        from authlib.integrations.requests_client import OAuth2Session
        from authlib.jose import JsonWebToken
        from authlib.oidc.core import CodeIDToken

        with self.lock:
            pending = self.pending.pop(state, None)
        if (
            not pending
            or not secrets.compare_digest(state, browser_state)
            or time.monotonic() - pending[0] > 300
        ):
            raise ServiceError("SSO_STATE_INVALID", "Expired or invalid login", 401)
        _, nonce, verifier, redirect, metadata = pending
        client_id = os.environ["OIDC_CLIENT_ID"]
        client = OAuth2Session(
            client_id, os.environ.get("OIDC_CLIENT_SECRET"), redirect_uri=redirect
        )
        token = client.fetch_token(
            metadata["token_endpoint"], code=code, code_verifier=verifier, timeout=10
        )
        with urllib.request.urlopen(metadata["jwks_uri"], timeout=10) as r:
            keys = json.load(r)
        claims = JsonWebToken(["RS256", "ES256"]).decode(
            token["id_token"],
            keys,
            claims_cls=CodeIDToken,
            claims_options={
                "iss": {"essential": True, "value": metadata["issuer"]},
                "aud": {"essential": True, "value": client_id},
            },
            claims_params={
                "nonce": nonce,
                "client_id": client_id,
                "access_token": token.get("access_token"),
            },
        )
        claims.validate(leeway=30)
        admitted = json.loads(os.environ.get("OIDC_ALLOWED_SUBJECTS", "[]"))
        if claims.get("sub") not in admitted:
            raise ServiceError(
                "SSO_SUBJECT_FORBIDDEN", "Account is outside the admitted subjects", 403
            )
        return claims["sub"]
