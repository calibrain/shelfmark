"""OIDC Flask route handlers using Authlib.

Registers /api/auth/oidc/login and /api/auth/oidc/callback endpoints.
Business logic remains in oidc_auth.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol, TypeGuard
from urllib.parse import urlencode, urlsplit, urlunsplit

from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.flask_client import OAuth
from authlib.integrations.requests_client import OAuth2Session
from flask import Flask, jsonify, redirect, request, session
from joserfc.errors import InvalidClaimError

from shelfmark.core.config import config as app_config
from shelfmark.core.external_user_linking import UNSET
from shelfmark.core.logger import setup_logger
from shelfmark.core.oidc_auth import (
    extract_user_info,
    parse_avatar_url,
    parse_group_claims,
    provision_oidc_user,
)
from shelfmark.core.request_helpers import normalize_optional_text
from shelfmark.core.session_auth import stamp_session_nonce
from shelfmark.download.network import NetworkRules

if TYPE_CHECKING:
    from flask.typing import ResponseReturnValue

    from shelfmark.api.websocket import WebSocketManager
    from shelfmark.core.user_db import UserDB

logger = setup_logger(__name__)
oauth = OAuth()


class _OidcSession(NetworkRules, OAuth2Session):
    """authlib's requests session with the Settings → Network proxy and TLS rules."""


_RETURN_TO_SESSION_KEY = "oidc_return_to"
_DEFAULT_AVATAR_CLAIM = "picture"
_AVATAR_LOOKUP_TIMEOUT_SECONDS = 10
_OIDC_CLIENT_ERRORS = (OAuthError, OSError, RuntimeError, TypeError, ValueError)
_EMPTY_JWKS_MESSAGE = (
    "Authentication failed: the identity provider returned no token signing keys "
    "(empty JWKS). If you use Authentik, select a Signing Key in the provider "
    "settings and try again."
)


class _ClaimsMappingLike(Protocol):
    """Protocol for Authlib claims payloads that expose a to_dict method."""

    def to_dict(self) -> Mapping[object, object]: ...


def _has_claims_to_dict(candidate: object) -> TypeGuard[_ClaimsMappingLike]:
    """Return True when a claims object exposes a callable to_dict method."""
    return callable(getattr(candidate, "to_dict", None))


def _normalize_claim_mapping(raw_claims: Mapping[object, object]) -> dict[str, Any]:
    """Return only string-keyed claims for downstream OIDC helpers."""
    return {key: value for key, value in raw_claims.items() if isinstance(key, str)}


def _normalize_claims(raw_claims: object) -> dict[str, Any]:
    """Return a plain dict for claims from Authlib token/userinfo payloads."""
    if raw_claims is None:
        return {}
    if isinstance(raw_claims, Mapping):
        return _normalize_claim_mapping(raw_claims)
    if _has_claims_to_dict(raw_claims):
        converted_claims = raw_claims.to_dict()
        if isinstance(converted_claims, Mapping):
            return _normalize_claim_mapping(converted_claims)
    return {}


def _has_claim_value(claims: dict[str, Any], key: str) -> bool:
    """Return True when claims include a non-blank string for key."""
    value = claims.get(key)
    return isinstance(value, str) and bool(value.strip())


def _has_username_or_email(claims: dict[str, Any]) -> bool:
    """Return True when claims include a usable username or email."""
    return any(_has_claim_value(claims, key) for key in ("preferred_username", "email"))


def _merge_userinfo_claims(
    claims: dict[str, Any], fetched_claims: dict[str, Any]
) -> dict[str, Any]:
    """Merge fetched userinfo claims over the ID token claims.

    Userinfo for a different subject is ignored, as OpenID Connect Core 5.3.2
    requires, so it cannot change which account is selected. When userinfo
    returns a different email, the token's ``email_verified`` is dropped so it
    cannot vouch for an address it was not issued for.
    """
    token_subject = claims.get("sub")
    if token_subject and fetched_claims.get("sub") != token_subject:
        logger.error(
            "OIDC userinfo subject does not match the ID token subject; ignoring userinfo claims"
        )
        return claims
    if fetched_claims.get("email") not in (None, claims.get("email")):
        claims = {key: value for key, value in claims.items() if key != "email_verified"}
    return {**claims, **fetched_claims}


def _fetch_userinfo(client: Any, token: Any, **kwargs: Any) -> dict[str, Any]:
    """Request the userinfo claims, or return an empty dict when that fails."""
    try:
        try:
            return _normalize_claims(client.userinfo(token=token, **kwargs))
        except TypeError:
            return _normalize_claims(client.userinfo(**kwargs))
    except Exception:
        logger.exception("Failed to fetch OIDC userinfo")
        return {}


def _get_avatar_url(
    client: Any,
    token: Any,
    claims: dict[str, Any],
    fetched_claims: dict[str, Any] | None,
    avatar_claim: str,
) -> str | None | object:
    """Return the avatar URL, None when the user has none, or UNSET when that is unknown.

    A custom claim may only be served by the userinfo endpoint. A response requested here is
    read for the avatar alone, so it cannot change the account or role the login gets.
    """
    if _has_claim_value(claims, avatar_claim):
        return parse_avatar_url(claims[avatar_claim])
    if fetched_claims is None:
        if avatar_claim == _DEFAULT_AVATAR_CLAIM:
            return None
        fetched_claims = _fetch_userinfo(client, token, timeout=_AVATAR_LOOKUP_TIMEOUT_SECONDS)
    if fetched_claims.get("sub") != claims.get("sub"):
        return UNSET
    return parse_avatar_url(fetched_claims.get(avatar_claim))


def _is_email_verified(claims: dict[str, Any]) -> bool:
    """Return True when claims explicitly mark the email address as verified."""
    email_verified = claims.get("email_verified")
    if isinstance(email_verified, bool):
        return email_verified
    if isinstance(email_verified, str):
        return email_verified.strip().lower() == "true"
    return False


def _login_error_url(message: str) -> str:
    """Build a login URL (with script_root) that includes an OIDC error message."""
    script_root = request.script_root.rstrip("/")
    login_url = f"{script_root}/login" if script_root else "/login"
    params = {"oidc_error": message}
    return_to = _get_pending_return_to()
    if return_to and return_to != "/":
        params["return_to"] = return_to
    return f"{login_url}?{urlencode(params)}"


def _normalize_return_to(raw_return_to: object) -> str | None:
    """Return a safe app-relative post-login target."""
    if not isinstance(raw_return_to, str):
        return None

    value = raw_return_to.strip()
    if not value or not value.startswith("/") or value.startswith("//"):
        return None

    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc or "\\" in parsed.path:
        return None

    script_root = request.script_root.rstrip("/")
    path = parsed.path or "/"
    if script_root:
        if path == script_root:
            path = "/"
        elif path.startswith(f"{script_root}/"):
            path = path[len(script_root) :] or "/"

    if path in {"/login", "/api"} or path.startswith(("/login/", "/api/")):
        return None

    return urlunsplit(("", "", path, parsed.query, parsed.fragment))


def _idp_jwks_has_no_keys(client: Any) -> bool:
    """Return True when the IdP's JWKS document verifiably contains no signing keys."""
    try:
        jwk_set = client.fetch_jwk_set(force=True)
    except (*_OIDC_CLIENT_ERRORS, KeyError):
        return False
    if not isinstance(jwk_set, Mapping):
        return False
    return not jwk_set.get("keys")


def _get_pending_return_to(*, clear: bool = False) -> str | None:
    """Read the pending post-login target from the session."""
    raw_return_to = (
        session.pop(_RETURN_TO_SESSION_KEY, None) if clear else session.get(_RETURN_TO_SESSION_KEY)
    )
    normalized = _normalize_return_to(raw_return_to)
    if normalized is None and not clear:
        session.pop(_RETURN_TO_SESSION_KEY, None)
    return normalized


def _post_login_redirect_target(return_to: str | None) -> str:
    """Build the final redirect target, honoring script_root when present."""
    normalized = _normalize_return_to(return_to) or "/"
    script_root = request.script_root.rstrip("/")
    if not script_root:
        return normalized
    if normalized == "/":
        return f"{script_root}/"
    return f"{script_root}{normalized}"


def _get_oidc_client() -> tuple[Any, dict[str, Any]]:
    """Register and return an OIDC client from the current security config."""
    discovery_url = str(app_config.get("OIDC_DISCOVERY_URL", "") or "")
    client_id = str(app_config.get("OIDC_CLIENT_ID", "") or "")

    if not discovery_url or not client_id:
        msg = "OIDC not configured"
        raise ValueError(msg)

    configured_scopes = app_config.get("OIDC_SCOPES", ["openid", "email", "profile"])
    if isinstance(configured_scopes, list):
        scope_values = [str(scope).strip() for scope in configured_scopes if str(scope).strip()]
    elif isinstance(configured_scopes, str):
        delimiter = "," if "," in configured_scopes else " "
        scope_values = [
            scope.strip() for scope in configured_scopes.split(delimiter) if scope.strip()
        ]
    else:
        scope_values = []

    scopes = list(dict.fromkeys(["openid", *scope_values]))

    admin_group_value = app_config.get("OIDC_ADMIN_GROUP", "")
    admin_group = admin_group_value.strip() if isinstance(admin_group_value, str) else ""
    group_claim_value = app_config.get("OIDC_GROUP_CLAIM", "groups")
    group_claim = (
        group_claim_value.strip()
        if isinstance(group_claim_value, str) and group_claim_value.strip()
        else "groups"
    )
    use_admin_group = app_config.get("OIDC_USE_ADMIN_GROUP", True)
    request_group_scope = bool(app_config.get("OIDC_REQUEST_GROUP_SCOPE", True))
    if (
        admin_group
        and use_admin_group
        and request_group_scope
        and group_claim
        and group_claim not in scopes
    ):
        scopes.append(group_claim)

    display_name_claim_value = app_config.get("OIDC_DISPLAY_NAME_CLAIM", "name")
    display_name_claim = (
        display_name_claim_value.strip()
        if isinstance(display_name_claim_value, str) and display_name_claim_value.strip()
        else "name"
    )

    avatar_claim_value = app_config.get("OIDC_AVATAR_CLAIM", _DEFAULT_AVATAR_CLAIM)
    avatar_claim = normalize_optional_text(avatar_claim_value) or _DEFAULT_AVATAR_CLAIM

    oauth._clients.pop("shelfmark_idp", None)
    oauth.register(
        name="shelfmark_idp",
        client_id=client_id,
        client_secret=app_config.get("OIDC_CLIENT_SECRET", ""),
        server_metadata_url=discovery_url,
        client_kwargs={
            "scope": " ".join(scopes),
            "code_challenge_method": "S256",
        },
        overwrite=True,
    )

    client = oauth.create_client("shelfmark_idp")
    if client is None:
        msg = "OIDC client initialization failed"
        raise RuntimeError(msg)
    # authlib builds a fresh session for each call: the discovery document and the JWKS
    # (through _get_session, which skips compliance_fix), and the token exchange and
    # userinfo. Its own session class with the network rules covers all of them.
    client.client_cls = _OidcSession

    return client, {
        "OIDC_DISCOVERY_URL": discovery_url,
        "OIDC_GROUP_CLAIM": group_claim,
        "OIDC_DISPLAY_NAME_CLAIM": display_name_claim,
        "OIDC_AVATAR_CLAIM": avatar_claim,
        "OIDC_ADMIN_GROUP": admin_group,
        "OIDC_AUTO_PROVISION": app_config.get("OIDC_AUTO_PROVISION", True),
        "OIDC_USE_ADMIN_GROUP": use_admin_group,
        "OIDC_REQUEST_GROUP_SCOPE": request_group_scope,
    }


def register_oidc_routes(
    app: Flask, user_db: UserDB, ws_manager: WebSocketManager | None = None
) -> None:
    """Register OIDC authentication routes on the Flask app."""
    oauth.init_app(app)

    @app.route("/api/auth/oidc/login", methods=["GET"])
    def oidc_login() -> ResponseReturnValue:
        """Initiate OIDC login flow and redirect to the provider."""
        try:
            client, _ = _get_oidc_client()
            return_to = _normalize_return_to(request.args.get("return_to"))
            if return_to and return_to != "/":
                session[_RETURN_TO_SESSION_KEY] = return_to
            else:
                session.pop(_RETURN_TO_SESSION_KEY, None)
            redirect_uri = request.url_root.rstrip("/") + "/api/auth/oidc/callback"
            return client.authorize_redirect(redirect_uri)
        except ValueError:
            return jsonify({"error": "OIDC not configured"}), 500
        except Exception:
            logger.exception("OIDC login error")
            return jsonify({"error": "OIDC login failed"}), 500

    @app.route("/api/auth/oidc/callback", methods=["GET"])
    def oidc_callback() -> ResponseReturnValue:
        """Handle OIDC callback from identity provider."""
        try:
            error = request.args.get("error")
            if error:
                logger.warning("OIDC callback error from IdP: %s", error)
                return redirect(_login_error_url("Authentication failed"))

            client, config = _get_oidc_client()
            try:
                token = client.authorize_access_token()
            except InvalidClaimError as e:
                claim_name = getattr(e, "claim", "unknown")
                discovery_url = str(config.get("OIDC_DISCOVERY_URL", ""))
                provider_issuer = ""
                try:
                    metadata = client.load_server_metadata()
                    if isinstance(metadata, dict):
                        provider_issuer = str(metadata.get("issuer", ""))
                except _OIDC_CLIENT_ERRORS as metadata_error:
                    logger.debug(
                        "OIDC metadata lookup failed during claim diagnostics: %s",
                        metadata_error,
                    )

                logger.exception(
                    "OIDC callback claim validation failed: claim=%s discovery_url=%s provider_issuer=%s",
                    claim_name,
                    discovery_url or "<unset>",
                    provider_issuer or "<unknown>",
                )
                if claim_name == "iss":
                    msg = (
                        "OIDC issuer validation failed. Verify your discovery URL and IdP issuer/"
                        "external URL configuration."
                    )
                    return redirect(_login_error_url(msg))

                return redirect(
                    _login_error_url(f"OIDC token claim validation failed: {claim_name}")
                )
            except KeyError, ValueError:
                # An IdP serving an empty JWKS document (e.g. an Authentik provider
                # with no Signing Key selected) surfaces as KeyError('keys') while
                # importing the key set. Test Connection only validates discovery,
                # so this is the first place the misconfiguration becomes visible.
                if _idp_jwks_has_no_keys(client):
                    logger.exception(
                        "OIDC callback failed: the IdP JWKS document contains no signing keys"
                    )
                    return redirect(_login_error_url(_EMPTY_JWKS_MESSAGE))
                raise
            claims = _normalize_claims(token.get("userinfo"))
            display_name_claim = str(config.get("OIDC_DISPLAY_NAME_CLAIM", "name") or "name")

            fetched_claims: dict[str, Any] | None = None
            # If userinfo is missing or claims are too sparse, request it explicitly.
            # A custom display-name claim may only be served by the userinfo endpoint.
            if (
                not claims
                or not _has_username_or_email(claims)
                or (
                    display_name_claim != "name"
                    and not _has_claim_value(claims, display_name_claim)
                )
            ):
                fetched_claims = _fetch_userinfo(client, token)
                if fetched_claims:
                    claims = _merge_userinfo_claims(claims, fetched_claims)

            if not claims:
                msg = "OIDC authentication failed: missing user claims"
                logger.error(msg)
                return redirect(_login_error_url(msg))

            group_claim = config.get("OIDC_GROUP_CLAIM", "groups")
            admin_group = config.get("OIDC_ADMIN_GROUP", "")
            use_admin_group = config.get("OIDC_USE_ADMIN_GROUP", True)
            auto_provision = config.get("OIDC_AUTO_PROVISION", True)

            user_info = extract_user_info(claims, display_name_claim=display_name_claim)
            avatar_claim = str(config.get("OIDC_AVATAR_CLAIM") or _DEFAULT_AVATAR_CLAIM)
            avatar_url = _get_avatar_url(client, token, claims, fetched_claims, avatar_claim)
            if avatar_url is not UNSET:
                user_info["avatar_url"] = avatar_url
            groups = parse_group_claims(claims, group_claim)

            is_admin = None
            if admin_group and use_admin_group:
                is_admin = admin_group in groups

            allow_email_link = bool(user_info.get("email")) and _is_email_verified(claims)
            if user_info.get("email") and not allow_email_link:
                logger.debug(
                    "OIDC email %s is not marked verified by the IdP; skipping "
                    "email-based account linking",
                    user_info["email"],
                )
            known_subject = user_db.get_user(oidc_subject=user_info["oidc_subject"])
            user = provision_oidc_user(
                user_db,
                user_info,
                is_admin=is_admin,
                allow_email_link=allow_email_link,
                allow_create=bool(auto_provision),
            )
            if user is None:
                logger.warning(
                    "OIDC login rejected: auto-provision disabled for %s",
                    user_info["username"],
                )
                return redirect(_login_error_url("Account not found. Contact your administrator."))

            if ws_manager is not None and known_subject is None and not user["password_hash"]:
                # Linking ended the account's sessions, unless it is an admin who kept theirs.
                ws_manager.disconnect_user(user["id"])

            session["user_id"] = user["username"]
            session["is_admin"] = user.get("role") == "admin"
            session["db_user_id"] = user["id"]
            stamp_session_nonce(session, user)
            session.permanent = True

            logger.info("OIDC login successful: %s (admin=%s)", user["username"], is_admin)
            return redirect(_post_login_redirect_target(_get_pending_return_to(clear=True)))

        except ValueError as e:
            logger.exception("OIDC callback error")
            return redirect(_login_error_url(str(e)))
        except Exception:
            logger.exception("OIDC callback error")
            return redirect(_login_error_url("Authentication failed"))
