import json
import os
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from authlib.jose import JsonWebKey, JsonWebToken

from device_agent.device_service import ServiceError
from device_agent.sso import SingleSignOn


class SsoTests(unittest.TestCase):
    def test_signed_token_state_nonce_admission_and_replay(self):
        key = JsonWebKey.generate_key("RSA", 2048, is_private=True)
        public = {"keys": [key.as_dict(is_private=False)]}
        metadata = {
            "issuer": "https://identity.example",
            "authorization_endpoint": "https://identity.example/auth",
            "token_endpoint": "https://identity.example/token",
            "jwks_uri": "https://identity.example/keys",
        }
        with patch.dict(
            os.environ, {"OIDC_CLIENT_ID": "care", "OIDC_ALLOWED_SUBJECTS": '["student"]'}
        ):
            sso = SingleSignOn()
            with patch.object(sso, "metadata", return_value=metadata):
                url, state = sso.begin("http://127.0.0.1:3010/api/auth/sso/callback")
            params = parse_qs(urlsplit(url).query)
            self.assertEqual(params["code_challenge_method"], ["S256"])
            now = int(time.time())
            signed = (
                JsonWebToken(["RS256"])
                .encode(
                    {"alg": "RS256"},
                    {
                        "iss": metadata["issuer"],
                        "sub": "student",
                        "aud": "care",
                        "iat": now,
                        "exp": now + 60,
                        "nonce": params["nonce"][0],
                    },
                    key,
                )
                .decode()
            )
            response = Mock()
            response.read.return_value = json.dumps(public).encode()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            with (
                patch(
                    "authlib.integrations.requests_client.OAuth2Session.fetch_token",
                    return_value={"id_token": signed},
                ),
                patch("urllib.request.urlopen", return_value=response),
            ):
                self.assertEqual(sso.complete(state, "code", state), "student")
            with self.assertRaises(ServiceError):
                sso.complete(state, "code", state)

    def test_browser_state_mismatch_is_rejected(self):
        sso = SingleSignOn()
        sso.pending["state"] = (time.monotonic(), "nonce", "verifier", "uri", {})
        with self.assertRaises(ServiceError) as caught:
            sso.complete("state", "code", "other")
        self.assertEqual(caught.exception.code, "SSO_STATE_INVALID")
