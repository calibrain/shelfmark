"""Tests for OIDC Flask route handlers using Authlib transport."""

import os
import tempfile
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from authlib.oidc.core import CodeIDToken
from flask import Flask, redirect
from joserfc.errors import InvalidClaimError

from shelfmark.core.user_db import UserDB


def _get_oidc_error(resp) -> str | None:
    """Extract the oidc_error query param from a redirect response."""
    assert resp.status_code == 302
    parsed = urlparse(resp.headers["Location"])
    params = parse_qs(parsed.query)
    errors = params.get("oidc_error", [])
    return errors[0] if errors else None


def _config_getter(values: dict[str, object]):
    def _get(key: str, default: object = None, user_id: object = None):
        return values.get(key, default)

    return _get


@pytest.fixture
def db_path():
    with tempfile.TemporaryDirectory() as tmpdir:
        yield os.path.join(tmpdir, "shelfmark.db")


@pytest.fixture
def user_db(db_path):
    db = UserDB(db_path)
    db.initialize()
    return db


MOCK_OIDC_CONFIG = {
    "AUTH_METHOD": "oidc",
    "OIDC_DISCOVERY_URL": "https://auth.example.com/.well-known/openid-configuration",
    "OIDC_CLIENT_ID": "shelfmark",
    "OIDC_CLIENT_SECRET": "secret123",
    "OIDC_SCOPES": ["openid", "email", "profile", "groups"],
    "OIDC_GROUP_CLAIM": "groups",
    "OIDC_ADMIN_GROUP": "shelfmark-admins",
    "OIDC_AUTO_PROVISION": True,
    "OIDC_USE_ADMIN_GROUP": True,
}


@pytest.fixture
def ws_manager():
    return Mock()


@pytest.fixture
def app(user_db, ws_manager):
    from shelfmark.core.oidc_routes import register_oidc_routes

    test_app = Flask(__name__)
    test_app.config["SECRET_KEY"] = "test-secret"
    test_app.config["TESTING"] = True
    register_oidc_routes(test_app, user_db, ws_manager=ws_manager)
    return test_app


@pytest.fixture
def client(app):
    return app.test_client()


class TestOIDCClientRegistration:
    @patch(
        "shelfmark.core.oidc_routes.app_config.get", side_effect=_config_getter(MOCK_OIDC_CONFIG)
    )
    @patch("shelfmark.core.oidc_routes.oauth.create_client")
    @patch("shelfmark.core.oidc_routes.oauth.register")
    def test_registers_client_with_pkce_and_expected_scopes(
        self, mock_register, mock_create_client, _mock_config
    ):
        from shelfmark.core.oidc_routes import _get_oidc_client

        fake_client = Mock()
        mock_create_client.return_value = fake_client

        client_obj, config = _get_oidc_client()

        assert client_obj is fake_client
        assert config["OIDC_DISCOVERY_URL"] == MOCK_OIDC_CONFIG["OIDC_DISCOVERY_URL"]
        kwargs = mock_register.call_args.kwargs
        assert kwargs["name"] == "shelfmark_idp"
        assert kwargs["server_metadata_url"] == MOCK_OIDC_CONFIG["OIDC_DISCOVERY_URL"]
        assert kwargs["overwrite"] is True
        assert kwargs["client_kwargs"]["code_challenge_method"] == "S256"
        assert set(kwargs["client_kwargs"]["scope"].split()) == {
            "openid",
            "email",
            "profile",
            "groups",
        }

    @patch("shelfmark.core.oidc_routes.app_config.get")
    @patch("shelfmark.core.oidc_routes.oauth.create_client")
    @patch("shelfmark.core.oidc_routes.oauth.register")
    def test_does_not_append_group_claim_when_admin_group_auth_disabled(
        self, mock_register, mock_create_client, mock_config
    ):
        from shelfmark.core.oidc_routes import _get_oidc_client

        config = {
            **MOCK_OIDC_CONFIG,
            "OIDC_SCOPES": ["openid", "email", "profile"],
            "OIDC_USE_ADMIN_GROUP": False,
            "OIDC_GROUP_CLAIM": "groups",
        }
        mock_config.side_effect = _config_getter(config)
        mock_create_client.return_value = Mock()

        _get_oidc_client()

        scope_str = mock_register.call_args.kwargs["client_kwargs"]["scope"]
        assert "groups" not in scope_str.split()

    @pytest.mark.parametrize(
        ("request_group_scope", "expected_scopes"),
        [
            (False, ["openid", "email", "profile"]),
            (True, ["openid", "email", "profile", "groups"]),
        ],
    )
    @patch("shelfmark.core.oidc_routes.app_config.get")
    @patch("shelfmark.core.oidc_routes.oauth.create_client")
    @patch("shelfmark.core.oidc_routes.oauth.register")
    def test_request_group_scope_controls_group_claim_in_scopes(
        self,
        mock_register,
        mock_create_client,
        mock_config,
        request_group_scope,
        expected_scopes,
    ):
        from shelfmark.core.oidc_routes import _get_oidc_client

        config = {
            **MOCK_OIDC_CONFIG,
            "OIDC_SCOPES": ["openid", "email", "profile"],
            "OIDC_USE_ADMIN_GROUP": True,
            "OIDC_REQUEST_GROUP_SCOPE": request_group_scope,
            "OIDC_GROUP_CLAIM": "groups",
            "OIDC_ADMIN_GROUP": "shelfmark-admins",
        }
        mock_config.side_effect = _config_getter(config)
        mock_create_client.return_value = Mock()

        _, registered_config = _get_oidc_client()

        scope_str = mock_register.call_args.kwargs["client_kwargs"]["scope"]
        assert scope_str.split() == expected_scopes
        assert registered_config["OIDC_REQUEST_GROUP_SCOPE"] is request_group_scope


class TestOIDCOutboundRequests:
    """authlib's own sessions follow the Settings → Network proxy and TLS rules (#1687)."""

    _NETWORK = {
        **MOCK_OIDC_CONFIG,
        "PROXY_MODE": "http",
        "HTTP_PROXY": "http://proxy.example.com:8118",
        "NO_PROXY": "",
        "CERTIFICATE_VALIDATION": "disabled",
    }

    @staticmethod
    def _reply(call):
        """Discovery points at a JWKS URL; the JWKS answer is an empty key set."""
        import json

        import requests

        body = (
            {"keys": []}
            if call["url"].endswith("/jwks")
            else {
                "issuer": "https://auth.example.com",
                "authorization_endpoint": "https://auth.example.com/authorize",
                "token_endpoint": "https://auth.example.com/token",
                "jwks_uri": "https://auth.example.com/jwks",
            }
        )
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(body).encode()
        response.url = call["url"]
        return response

    def test_discovery_and_jwks_at_login_use_the_proxy_and_tls_setting(self, app, sent_requests):
        """The two fetches authlib makes outside compliance_fix get the rules too."""
        from shelfmark.core.oidc_routes import _get_oidc_client

        sent_requests.respond = self._reply
        with (
            app.app_context(),
            patch(
                "shelfmark.core.oidc_routes.app_config.get",
                side_effect=_config_getter(self._NETWORK),
            ),
        ):
            client, _config = _get_oidc_client()
            client.server_metadata.pop("_loaded_at", None)
            client.load_server_metadata()
            client.fetch_jwk_set(force=True)

        proxy = {"http": "http://proxy.example.com:8118", "https": "http://proxy.example.com:8118"}
        assert [call["url"] for call in sent_requests.calls] == [
            "https://auth.example.com/.well-known/openid-configuration",
            "https://auth.example.com/jwks",
        ]
        assert all(call["proxies"] == proxy for call in sent_requests.calls)
        assert all(call["verify"] is False for call in sent_requests.calls)

    def test_the_token_exchange_session_follows_the_rules(self, app):
        """The session authlib builds for the token and userinfo calls is the network one."""
        from shelfmark.core.oidc_routes import _get_oidc_client
        from shelfmark.download.network import NetworkRules

        with (
            app.app_context(),
            patch(
                "shelfmark.core.oidc_routes.app_config.get",
                side_effect=_config_getter(self._NETWORK),
            ),
        ):
            client, _config = _get_oidc_client()

        assert isinstance(client._get_oauth_client(), NetworkRules)


class TestOIDCLoginEndpoint:
    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_login_redirects_to_provider(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_redirect.return_value = redirect("https://auth.example.com/authorize")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/login")

        assert resp.status_code == 302
        assert resp.headers["Location"].startswith("https://auth.example.com/authorize")
        fake_client.authorize_redirect.assert_called_once()
        redirect_uri = fake_client.authorize_redirect.call_args.args[0]
        assert redirect_uri.endswith("/api/auth/oidc/callback")

    @patch(
        "shelfmark.core.oidc_routes._get_oidc_client", side_effect=ValueError("OIDC not configured")
    )
    def test_login_returns_500_when_not_configured(self, _mock_get_client, client):
        resp = client.get("/api/auth/oidc/login")
        assert resp.status_code == 500
        assert resp.get_json()["error"] == "OIDC not configured"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_login_stores_valid_return_to_in_session(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_redirect.return_value = redirect("https://auth.example.com/authorize")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/login?return_to=%2F%3Fq%3DSanderson")

        assert resp.status_code == 302
        with client.session_transaction() as sess:
            assert sess["oidc_return_to"] == "/?q=Sanderson"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_login_ignores_unsafe_return_to(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_redirect.return_value = redirect("https://auth.example.com/authorize")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/login?return_to=https://evil.example.com/phish")

        assert resp.status_code == 302
        with client.session_transaction() as sess:
            assert "oidc_return_to" not in sess

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_login_ignores_api_return_to(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_redirect.return_value = redirect("https://auth.example.com/authorize")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/login?return_to=%2Fapi%2Fusers")

        assert resp.status_code == 302
        with client.session_transaction() as sess:
            assert "oidc_return_to" not in sess

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_login_ignores_backslash_return_to(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_redirect.return_value = redirect("https://auth.example.com/authorize")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/login?return_to=%2F%5Cevil.example.com%2Fphish")

        assert resp.status_code == 302
        with client.session_transaction() as sess:
            assert "oidc_return_to" not in sess

    @pytest.mark.parametrize(
        "raw",
        [
            "/\\evil.example.com",
            "/\\evil.example.com/phish",
            "/\\\\evil.example.com",
            "/\\/evil.example.com",
        ],
    )
    def test_normalize_return_to_rejects_backslash_paths(self, app, raw):
        from shelfmark.core.oidc_routes import _normalize_return_to

        with app.test_request_context("/api/auth/oidc/login"):
            assert _normalize_return_to(raw) is None

    def test_normalize_return_to_rejects_backslash_under_script_root(self, app):
        from shelfmark.core.oidc_routes import _normalize_return_to

        with app.test_request_context(
            "/shelfmark/api/auth/oidc/login",
            environ_overrides={"SCRIPT_NAME": "/shelfmark"},
        ):
            assert _normalize_return_to("/shelfmark/\\evil.example.com") is None

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("/", "/"),
            ("/settings", "/settings"),
            ("/search?q=x#frag", "/search?q=x#frag"),
        ],
    )
    def test_normalize_return_to_keeps_local_paths(self, app, raw, expected):
        from shelfmark.core.oidc_routes import _normalize_return_to

        with app.test_request_context("/api/auth/oidc/login"):
            assert _normalize_return_to(raw) == expected


class TestOIDCCallbackEndpoint:
    def test_normalize_claims_returns_empty_dict_for_invalid_mapping(self):
        from shelfmark.core.oidc_routes import _normalize_claims

        class BadClaims:
            def __iter__(self):
                raise TypeError("bad claims")

        assert _normalize_claims(BadClaims()) == {}

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_creates_session(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "user-123",
                "email": "john@example.com",
                "name": "John Doe",
                "preferred_username": "john",
                "groups": ["users"],
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        assert resp.status_code == 302
        fake_client.userinfo.assert_not_called()

        with client.session_transaction() as sess:
            assert sess["user_id"] == "john"
            assert sess["db_user_id"] is not None
            assert sess["is_admin"] is False
            assert sess.permanent is True

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_redirects_to_original_url_with_query(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_redirect.return_value = redirect("https://auth.example.com/authorize")
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "user-123",
                "email": "john@example.com",
                "name": "John Doe",
                "preferred_username": "john",
                "groups": ["users"],
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        login_resp = client.get("/api/auth/oidc/login?return_to=%2F%3Fq%3DSanderson")
        assert login_resp.status_code == 302

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        assert resp.status_code == 302

        parsed = urlparse(resp.headers["Location"])
        assert parsed.path == "/"
        assert parse_qs(parsed.query) == {"q": ["Sanderson"]}

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_redirects_to_original_url_with_script_root(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_redirect.return_value = redirect("https://auth.example.com/authorize")
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "user-123",
                "email": "john@example.com",
                "name": "John Doe",
                "preferred_username": "john",
                "groups": ["users"],
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        login_resp = client.get(
            "/api/auth/oidc/login?return_to=%2Frequests%3Fq%3DSanderson",
            environ_overrides={"SCRIPT_NAME": "/shelfmark"},
        )
        assert login_resp.status_code == 302

        resp = client.get(
            "/api/auth/oidc/callback?code=abc123&state=test-state",
            environ_overrides={"SCRIPT_NAME": "/shelfmark"},
        )
        assert resp.status_code == 302

        parsed = urlparse(resp.headers["Location"])
        assert parsed.path == "/shelfmark/requests"
        assert parse_qs(parsed.query) == {"q": ["Sanderson"]}

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_sets_admin_from_groups(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "admin-123",
                "email": "admin@example.com",
                "preferred_username": "admin",
                "groups": ["users", "shelfmark-admins"],
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        client.get("/api/auth/oidc/callback?code=abc123&state=test-state")

        with client.session_transaction() as sess:
            assert sess["is_admin"] is True

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_falls_back_to_userinfo_endpoint(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {}
        fake_client.userinfo.return_value = {
            "sub": "fallback-123",
            "email": "fallback@example.com",
            "preferred_username": "fallback",
            "groups": [],
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        assert resp.status_code == 302
        fake_client.userinfo.assert_called_once_with(token={})

        with client.session_transaction() as sess:
            assert sess["user_id"] == "fallback"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_falls_back_to_legacy_userinfo_signature(self, mock_get_client, client):
        fake_client = Mock()
        token = {"userinfo": {"sub": "legacy-sub"}}
        fake_client.authorize_access_token.return_value = token
        fake_client.userinfo.side_effect = [
            TypeError("legacy signature"),
            {
                "sub": "legacy-sub",
                "email": "legacy@example.com",
                "preferred_username": "legacy",
                "groups": [],
            },
        ]
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")

        assert resp.status_code == 302
        assert fake_client.userinfo.call_args_list[0].kwargs == {"token": token}
        assert fake_client.userinfo.call_args_list[1].kwargs == {}
        with client.session_transaction() as sess:
            assert sess["user_id"] == "legacy"
            assert sess["db_user_id"] is not None
            assert sess["is_admin"] is False

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_fetches_userinfo_when_token_claims_are_sparse(self, mock_get_client, client):
        fake_client = Mock()
        token = {"userinfo": {"sub": "sparse-sub"}}
        fake_client.authorize_access_token.return_value = token
        fake_client.userinfo.return_value = {
            "sub": "sparse-sub",
            "email": "sparse@example.com",
            "preferred_username": "sparse-user",
            "groups": [],
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")

        assert resp.status_code == 302
        fake_client.userinfo.assert_called_once_with(token=token)
        with client.session_transaction() as sess:
            assert sess["user_id"] == "sparse-user"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_uses_sparse_claims_when_userinfo_fetch_fails(self, mock_get_client, client):
        fake_client = Mock()
        token = {"userinfo": {"sub": "fallback-sub"}}
        fake_client.authorize_access_token.return_value = token
        fake_client.userinfo.side_effect = RuntimeError("userinfo failed")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")

        assert resp.status_code == 302
        fake_client.userinfo.assert_called_once_with(token=token)
        with client.session_transaction() as sess:
            assert sess["user_id"] == "fallback-sub"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_redirects_with_error_when_claims_missing(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {}
        fake_client.userinfo.side_effect = RuntimeError("userinfo failed")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "missing user claims" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_redirects_with_issuer_guidance_on_invalid_issuer_claim(
        self, mock_get_client, client
    ):
        fake_client = Mock()
        fake_client.authorize_access_token.side_effect = InvalidClaimError("iss")
        fake_client.load_server_metadata.return_value = {
            "issuer": "https://auth.example.com/application/o/shelfmark/"
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "issuer validation failed" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_tolerates_metadata_lookup_failure_during_claim_diagnostics(
        self, mock_get_client, client
    ):
        fake_client = Mock()
        fake_client.authorize_access_token.side_effect = InvalidClaimError("iss")
        fake_client.load_server_metadata.side_effect = RuntimeError("metadata failed")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "issuer validation failed" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_gives_issuer_guidance_for_the_error_authlib_really_raises(
        self, mock_get_client, client
    ):
        # Authlib validates the ID token with joserfc, so the error that reaches the route is
        # joserfc's. Raising it from a real CodeIDToken keeps this test honest if the class moves.
        def validate_wrong_issuer(*_args, **_kwargs):
            CodeIDToken(
                {
                    "iss": "https://other.example.com",
                    "sub": "u",
                    "aud": "a",
                    "exp": 4102444800,
                    "iat": 1,
                },
                {},
                {"iss": {"essential": True, "value": "https://auth.example.com"}},
            ).validate()

        fake_client = Mock()
        fake_client.authorize_access_token.side_effect = validate_wrong_issuer
        fake_client.load_server_metadata.return_value = {"issuer": "https://auth.example.com"}
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "issuer validation failed" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_redirects_with_signing_key_guidance_on_empty_jwks(
        self, mock_get_client, client
    ):
        fake_client = Mock()
        fake_client.authorize_access_token.side_effect = KeyError("keys")
        fake_client.fetch_jwk_set.return_value = {}
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "no token signing keys" in error
        assert "Signing Key" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_uses_generic_error_when_jwks_has_keys(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_access_token.side_effect = KeyError("keys")
        fake_client.fetch_jwk_set.return_value = {"keys": [{"kty": "RSA", "kid": "abc"}]}
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error == "Authentication failed"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_uses_generic_error_when_jwks_diagnosis_fails(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_access_token.side_effect = KeyError("keys")
        fake_client.fetch_jwk_set.side_effect = RuntimeError("jwks fetch failed")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error == "Authentication failed"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_redirects_when_auto_provision_disabled_and_no_email_match(
        self, mock_get_client, client
    ):
        config = {**MOCK_OIDC_CONFIG, "OIDC_AUTO_PROVISION": False}
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "unknown-user",
                "preferred_username": "unknown",
                "groups": [],
            }
        }
        mock_get_client.return_value = (fake_client, config)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "Account not found" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_links_pre_created_user_by_email_when_no_provision(
        self, mock_get_client, client, user_db
    ):
        config = {**MOCK_OIDC_CONFIG, "OIDC_AUTO_PROVISION": False}
        user_db.create_user(username="alice", email="alice@example.com", password_hash="hash")

        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "oidc-alice-sub",
                "email": "alice@example.com",
                "email_verified": True,
                "preferred_username": "alice_oidc",
                "groups": [],
            }
        }
        mock_get_client.return_value = (fake_client, config)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        assert resp.status_code == 302

        with client.session_transaction() as sess:
            assert sess["user_id"] == "alice"
            assert sess.get("db_user_id") is not None

    @pytest.mark.parametrize("stays_admin", [False, True])
    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_disconnects_live_sockets_only_when_linking_ends_sessions(
        self, mock_get_client, client, user_db, ws_manager, stays_admin
    ):
        role, groups = ("admin", ["shelfmark-admins"]) if stays_admin else ("user", [])
        local = user_db.create_user(
            username="alice", email="alice@example.com", password_hash="hash", role=role
        )
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "oidc-alice-sub",
                "email": "alice@example.com",
                "email_verified": True,
                "preferred_username": "alice",
                "groups": groups,
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        for _ in range(2):
            client.get("/api/auth/oidc/callback?code=abc123&state=test-state")

        calls = [args for args, _ in ws_manager.disconnect_user.call_args_list]
        assert calls == ([] if stays_admin else [(local["id"],)])

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_does_not_link_when_no_email_and_no_provision(
        self, mock_get_client, client, user_db
    ):
        config = {**MOCK_OIDC_CONFIG, "OIDC_AUTO_PROVISION": False}
        user_db.create_user(username="bob", email="bob@example.com", password_hash="hash")

        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "oidc-bob-sub",
                "preferred_username": "bob_oidc",
                "groups": [],
            }
        }
        mock_get_client.return_value = (fake_client, config)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "Account not found" in error

        updated_user = user_db.get_user(username="bob")
        assert updated_user["oidc_subject"] is None

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_redirects_on_idp_error(self, mock_get_client, client):
        mock_get_client.return_value = (Mock(), MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?error=access_denied")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "Authentication failed" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_error_redirect_honors_script_root(self, mock_get_client, client):
        mock_get_client.return_value = (Mock(), MOCK_OIDC_CONFIG)

        resp = client.get(
            "/api/auth/oidc/callback?error=access_denied",
            environ_overrides={"SCRIPT_NAME": "/shelfmark"},
        )

        assert resp.status_code == 302
        parsed = urlparse(resp.headers["Location"])
        assert parsed.path == "/shelfmark/login"
        error = _get_oidc_error(resp)
        assert error is not None
        assert "Authentication failed" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_preserves_return_to_on_error_redirect(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_redirect.return_value = redirect("https://auth.example.com/authorize")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        login_resp = client.get("/api/auth/oidc/login?return_to=%2Frequests%3Fq%3DSanderson")
        assert login_resp.status_code == 302

        resp = client.get("/api/auth/oidc/callback?error=access_denied")

        assert resp.status_code == 302
        parsed = urlparse(resp.headers["Location"])
        assert parsed.path == "/login"
        assert parse_qs(parsed.query)["return_to"] == ["/requests?q=Sanderson"]
        error = _get_oidc_error(resp)
        assert error is not None
        assert "Authentication failed" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_redirects_on_generic_exception(self, mock_get_client, client):
        fake_client = Mock()
        fake_client.authorize_access_token.side_effect = RuntimeError("unexpected")
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "Authentication failed" in error

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_links_to_existing_user_by_email(self, mock_get_client, client, user_db):
        """OIDC login with matching email should link to existing local user."""
        user_db.create_user(username="localuser", email="shared@example.com", password_hash="hash")

        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "oidc-new-sub",
                "email": "shared@example.com",
                "email_verified": True,
                "preferred_username": "oidcuser",
                "groups": [],
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        assert resp.status_code == 302

        with client.session_transaction() as sess:
            assert sess["user_id"] == "localuser"

        linked = user_db.get_user(username="localuser")
        assert linked["oidc_subject"] == "oidc-new-sub"
        assert linked["auth_source"] == "oidc"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_creates_new_user_when_no_email_match(self, mock_get_client, client, user_db):
        """OIDC login without matching email creates a new user."""
        user_db.create_user(username="existing", email="other@example.com", password_hash="hash")

        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "oidc-nomatch",
                "email": "different@example.com",
                "email_verified": True,
                "preferred_username": "newuser",
                "groups": [],
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        assert resp.status_code == 302

        with client.session_transaction() as sess:
            assert sess["user_id"] == "newuser"

        original = user_db.get_user(username="existing")
        assert original["oidc_subject"] is None

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_does_not_link_with_unverified_email(self, mock_get_client, client, user_db):
        """OIDC login should not link by email when email_verified is false."""
        user_db.create_user(username="existing", email="shared@example.com", password_hash="hash")

        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "oidc-unverified",
                "email": "shared@example.com",
                "email_verified": False,
                "preferred_username": "attackeruser",
                "groups": [],
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        assert resp.status_code == 302

        with client.session_transaction() as sess:
            assert sess["user_id"] == "attackeruser"

        original = user_db.get_user(username="existing")
        assert original["oidc_subject"] is None

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_rejects_unverified_email_link_when_no_provision(
        self, mock_get_client, client, user_db
    ):
        """OIDC login should not link by unverified email when creation is disabled."""
        config = {**MOCK_OIDC_CONFIG, "OIDC_AUTO_PROVISION": False}
        user_db.create_user(username="existing", email="shared@example.com", password_hash="hash")

        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "oidc-unverified-no-provision",
                "email": "shared@example.com",
                "email_verified": False,
                "preferred_username": "attackeruser",
                "groups": [],
            }
        }
        mock_get_client.return_value = (fake_client, config)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        error = _get_oidc_error(resp)
        assert error is not None
        assert "Account not found" in error

        original = user_db.get_user(username="existing")
        assert original["oidc_subject"] is None

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_no_email_link_when_oidc_has_no_email(self, mock_get_client, client, user_db):
        """OIDC login without email in claims should not attempt email linking."""
        user_db.create_user(username="existing", email="existing@example.com", password_hash="hash")

        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "oidc-noemail",
                "preferred_username": "noemailuser",
                "groups": [],
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        resp = client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
        assert resp.status_code == 302

        with client.session_transaction() as sess:
            assert sess["user_id"] == "noemailuser"

        original = user_db.get_user(username="existing")
        assert original["oidc_subject"] is None

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_uses_custom_display_name_claim_and_falls_back_to_name(
        self, mock_get_client, client, user_db
    ):
        config = {**MOCK_OIDC_CONFIG, "OIDC_DISPLAY_NAME_CLAIM": "nickname"}
        claims = {
            "sub": "nick-sub",
            "email": "nick@example.com",
            "name": "Real Name",
            "preferred_username": "nickuser",
            "groups": [],
        }
        fake_client = Mock()
        fake_client.authorize_access_token.side_effect = [
            {"userinfo": {**claims, "nickname": "ShelfNick"}},
            {"userinfo": claims},
        ]
        fake_client.userinfo.return_value = {}
        mock_get_client.return_value = (fake_client, config)

        assert client.get("/api/auth/oidc/callback?code=abc123&state=test-state").status_code == 302
        assert user_db.get_user(username="nickuser")["display_name"] == "ShelfNick"
        fake_client.userinfo.assert_not_called()

        assert client.get("/api/auth/oidc/callback?code=abc123&state=test-state").status_code == 302
        assert user_db.get_user(username="nickuser")["display_name"] == "Real Name"
        fake_client.userinfo.assert_called_once()

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_fetches_userinfo_for_custom_display_name_claim(
        self, mock_get_client, client, user_db
    ):
        config = {**MOCK_OIDC_CONFIG, "OIDC_DISPLAY_NAME_CLAIM": "nickname"}
        token = {
            "userinfo": {
                "sub": "info-sub",
                "email": "info@example.com",
                "name": "Real Name",
                "preferred_username": "infouser",
                "groups": [],
            }
        }
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = token
        fake_client.userinfo.return_value = {"sub": "info-sub", "nickname": "InfoNick"}
        mock_get_client.return_value = (fake_client, config)

        assert client.get("/api/auth/oidc/callback?code=abc123&state=test-state").status_code == 302

        fake_client.userinfo.assert_called_once_with(token=token)
        assert user_db.get_user(username="infouser")["display_name"] == "InfoNick"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_ignores_userinfo_for_a_different_subject(
        self, mock_get_client, client, user_db
    ):
        config = {**MOCK_OIDC_CONFIG, "OIDC_DISPLAY_NAME_CLAIM": "nickname"}
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "token-sub",
                "email": "token@example.com",
                "name": "Token Name",
                "preferred_username": "tokenuser",
                "groups": [],
            }
        }
        fake_client.userinfo.return_value = {
            "sub": "other-sub",
            "email": "other@example.com",
            "preferred_username": "otheruser",
            "nickname": "OtherNick",
        }
        mock_get_client.return_value = (fake_client, config)

        assert client.get("/api/auth/oidc/callback?code=abc123&state=test-state").status_code == 302

        fake_client.userinfo.assert_called_once()
        with client.session_transaction() as sess:
            assert sess["user_id"] == "tokenuser"
        user = user_db.get_user(username="tokenuser")
        assert user["oidc_subject"] == "token-sub"
        assert user["display_name"] == "Token Name"
        assert user_db.get_user(username="otheruser") is None

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_does_not_carry_email_verified_to_a_changed_userinfo_email(
        self, mock_get_client, client, user_db
    ):
        user_db.create_user(username="localuser", email="victim@example.com", password_hash="hash")
        config = {**MOCK_OIDC_CONFIG, "OIDC_DISPLAY_NAME_CLAIM": "nickname"}
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "verified-sub",
                "email": "verified@example.com",
                "email_verified": True,
                "preferred_username": "verifieduser",
                "groups": [],
            }
        }
        fake_client.userinfo.return_value = {
            "sub": "verified-sub",
            "email": "victim@example.com",
            "nickname": "Nick",
        }
        mock_get_client.return_value = (fake_client, config)

        assert client.get("/api/auth/oidc/callback?code=abc123&state=test-state").status_code == 302

        with client.session_transaction() as sess:
            assert sess["user_id"] == "verifieduser"
        assert user_db.get_user(username="localuser")["oidc_subject"] is None

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_keeps_email_verified_when_userinfo_email_matches(
        self, mock_get_client, client, user_db
    ):
        user_db.create_user(username="localuser", email="shared@example.com", password_hash="hash")
        config = {**MOCK_OIDC_CONFIG, "OIDC_DISPLAY_NAME_CLAIM": "nickname"}
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "shared-sub",
                "email": "shared@example.com",
                "email_verified": True,
                "preferred_username": "shareduser",
                "groups": [],
            }
        }
        fake_client.userinfo.return_value = {
            "sub": "shared-sub",
            "email": "shared@example.com",
            "nickname": "SharedNick",
        }
        mock_get_client.return_value = (fake_client, config)

        assert client.get("/api/auth/oidc/callback?code=abc123&state=test-state").status_code == 302

        with client.session_transaction() as sess:
            assert sess["user_id"] == "localuser"
        linked = user_db.get_user(username="localuser")
        assert linked["oidc_subject"] == "shared-sub"
        assert linked["display_name"] == "SharedNick"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_does_not_fetch_userinfo_for_missing_default_name_claim(
        self, mock_get_client, client
    ):
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "plain-sub",
                "email": "plain@example.com",
                "preferred_username": "plainuser",
                "groups": [],
            }
        }
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        assert client.get("/api/auth/oidc/callback?code=abc123&state=test-state").status_code == 302
        fake_client.userinfo.assert_not_called()

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_grants_admin_from_groups_without_request_group_scope(
        self, mock_get_client, client
    ):
        config = {
            **MOCK_OIDC_CONFIG,
            "OIDC_SCOPES": ["openid", "email", "profile"],
            "OIDC_REQUEST_GROUP_SCOPE": False,
        }
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {
                "sub": "tsidp-admin",
                "email": "tsidp@example.com",
                "preferred_username": "tsidp",
                "groups": ["shelfmark-admins"],
            }
        }
        mock_get_client.return_value = (fake_client, config)

        assert client.get("/api/auth/oidc/callback?code=abc123&state=test-state").status_code == 302
        with client.session_transaction() as sess:
            assert sess["is_admin"] is True

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_saves_avatar_and_follows_changes_at_each_login(
        self, mock_get_client, client, user_db
    ):
        claims = {"sub": "pic-sub", "email": "pic@example.com", "preferred_username": "picuser"}
        fake_client = Mock()
        fake_client.authorize_access_token.side_effect = [
            {"userinfo": {**claims, "picture": "https://img.example.com/1.png"}},
            {"userinfo": {**claims, "picture": "https://img.example.com/2.png"}},
            {"userinfo": claims},
        ]
        mock_get_client.return_value = (fake_client, MOCK_OIDC_CONFIG)

        saved = []
        for _ in range(3):
            client.get("/api/auth/oidc/callback?code=abc123&state=test-state")
            saved.append(user_db.get_user(username="picuser")["avatar_url"])

        assert saved == ["https://img.example.com/1.png", "https://img.example.com/2.png", None]
        fake_client.userinfo.assert_not_called()

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_fetches_userinfo_for_custom_avatar_claim(
        self, mock_get_client, client, user_db
    ):
        token = {
            "userinfo": {
                "sub": "av-sub",
                "email": "av@example.com",
                "preferred_username": "avuser",
            }
        }
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = token
        fake_client.userinfo.return_value = {
            "sub": "av-sub",
            "avatar": "https://img.example.com/av.png",
        }
        config = {**MOCK_OIDC_CONFIG, "OIDC_AVATAR_CLAIM": "avatar"}
        mock_get_client.return_value = (fake_client, config)

        client.get("/api/auth/oidc/callback?code=abc123&state=test-state")

        # Bounded, so a provider that hangs cannot hold up the login over an avatar.
        fake_client.userinfo.assert_called_once_with(token=token, timeout=10)
        assert user_db.get_user(username="avuser")["avatar_url"] == "https://img.example.com/av.png"

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_does_not_fall_back_from_a_custom_avatar_claim_to_picture(
        self, mock_get_client, client, user_db
    ):
        claims = {
            "sub": "nofb-sub",
            "preferred_username": "nofb",
            "picture": "https://img.example.com/p.png",
        }
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {"userinfo": claims}
        fake_client.userinfo.return_value = claims
        config = {**MOCK_OIDC_CONFIG, "OIDC_AVATAR_CLAIM": "avatar"}
        mock_get_client.return_value = (fake_client, config)

        client.get("/api/auth/oidc/callback?code=abc123&state=test-state")

        assert user_db.get_user(username="nofb")["avatar_url"] is None

    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_avatar_lookup_cannot_change_the_account_or_role(
        self, mock_get_client, client, user_db
    ):
        user_db.create_user(username="victim", oidc_subject="victim-sub", auth_source="oidc")
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {"sub": "me-sub", "preferred_username": "me", "groups": []}
        }
        fake_client.userinfo.return_value = {
            "sub": "me-sub",
            "preferred_username": "victim",
            "groups": ["shelfmark-admins"],
            "avatar": "https://img.example.com/me.png",
        }
        config = {**MOCK_OIDC_CONFIG, "OIDC_AVATAR_CLAIM": "avatar"}
        mock_get_client.return_value = (fake_client, config)

        client.get("/api/auth/oidc/callback?code=abc123&state=test-state")

        with client.session_transaction() as sess:
            assert sess["user_id"] == "me"
            assert sess["is_admin"] is False
        assert user_db.get_user(username="me")["avatar_url"] == "https://img.example.com/me.png"
        assert user_db.get_user(username="victim")["oidc_subject"] == "victim-sub"

    @pytest.mark.parametrize(
        "userinfo",
        [
            {"side_effect": OSError("userinfo is down")},
            {"return_value": {"sub": "other-sub", "avatar": "https://img.example.com/x.png"}},
        ],
    )
    @patch("shelfmark.core.oidc_routes._get_oidc_client")
    def test_callback_keeps_the_saved_avatar_when_the_lookup_fails(
        self, mock_get_client, client, user_db, userinfo
    ):
        user = user_db.create_user(
            username="keep",
            oidc_subject="keep-sub",
            auth_source="oidc",
            avatar_url="https://img.example.com/old.png",
        )
        fake_client = Mock()
        fake_client.authorize_access_token.return_value = {
            "userinfo": {"sub": "keep-sub", "preferred_username": "keep"}
        }
        fake_client.userinfo = Mock(**userinfo)
        config = {**MOCK_OIDC_CONFIG, "OIDC_AVATAR_CLAIM": "avatar"}
        mock_get_client.return_value = (fake_client, config)

        client.get("/api/auth/oidc/callback?code=abc123&state=test-state")

        with client.session_transaction() as sess:
            assert sess["user_id"] == "keep"
        saved = user_db.get_user(user_id=user["id"])["avatar_url"]
        assert saved == "https://img.example.com/old.png"
