"""OIDC authentication helpers.

Handles group claim parsing, user info extraction, and user provisioning.
Flask route handlers are registered separately in main.py.
"""

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from shelfmark.core.external_user_linking import UNSET, upsert_external_user

if TYPE_CHECKING:
    from shelfmark.core.user_db import UserDB

MAX_AVATAR_URL_LENGTH = 2048


def parse_group_claims(id_token: dict[str, Any], group_claim: str) -> list[str]:
    """Extract group list from an ID token claim.

    Supports list, comma-separated string, or pipe-separated string.
    Returns empty list if claim is missing.
    """
    raw = id_token.get(group_claim)
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(g).strip() for g in raw if str(g).strip()]
    if isinstance(raw, str):
        delimiter = "," if "," in raw else "|"
        return [g.strip() for g in raw.split(delimiter) if g.strip()]
    return []


def parse_avatar_url(value: object) -> str | None:
    """Return the claim value as an absolute http(s) URL, or None when it is not one."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    # Not printable covers control characters and lone surrogates, which SQLite cannot store.
    if len(url) > MAX_AVATAR_URL_LENGTH or not url.isprintable() or any(c in url for c in " \\"):
        return None
    try:
        parsed = urlsplit(url)
        # Reading the port raises ValueError when it is not a valid one.
        hostname, _ = parsed.hostname, parsed.port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not hostname or "@" in parsed.netloc:
        return None
    return url


def extract_user_info(
    id_token: dict[str, Any],
    *,
    display_name_claim: str = "name",
) -> dict[str, Any]:
    """Extract user info from OIDC ID token claims.

    Returns a dict with keys: oidc_subject, username, email, display_name.
    Reads display_name from `display_name_claim`, falling back to `name`.
    Falls back through preferred_username -> email -> sub for username.
    """
    sub = id_token.get("sub", "")
    email = id_token.get("email")
    claim_name = (display_name_claim or "").strip() or "name"
    raw_display_name = id_token.get(claim_name)
    if isinstance(raw_display_name, str) and raw_display_name.strip():
        display_name: str | None = raw_display_name.strip()
    elif claim_name != "name":
        fallback_name = id_token.get("name")
        display_name = (
            fallback_name.strip()
            if isinstance(fallback_name, str) and fallback_name.strip()
            else None
        )
    else:
        display_name = None
    username = id_token.get("preferred_username") or email or sub

    return {
        "oidc_subject": sub,
        "username": username,
        "email": email,
        "display_name": display_name,
    }


def provision_oidc_user(
    db: UserDB,
    user_info: dict[str, Any],
    *,
    is_admin: bool | None = None,
    allow_email_link: bool = False,
    allow_create: bool = True,
) -> dict[str, Any] | None:
    """Create or update a user from OIDC claims.

    Matching and collision handling use the shared external user linker:
    - OIDC subject first
    - optionally unique email linking (when `allow_email_link=True`)
    - username conflict resolution via numeric suffix.

    Returns None when no existing user is matchable and `allow_create=False`.
    """
    oidc_subject = user_info["oidc_subject"]
    if not oidc_subject:
        msg = "OIDC authentication failed: the provider sent no subject (sub)"
        raise ValueError(msg)
    user, _ = upsert_external_user(
        db,
        auth_source="oidc",
        username=user_info["username"] or oidc_subject,
        role="admin" if is_admin else "user",
        email=user_info.get("email"),
        display_name=user_info.get("display_name"),
        avatar_url=user_info.get("avatar_url", UNSET),
        subject_field="oidc_subject",
        subject=oidc_subject,
        allow_email_link=allow_email_link,
        sync_role=is_admin is not None,
        allow_create=allow_create,
        collision_strategy="suffix",
        context="oidc_login",
    )
    return user
