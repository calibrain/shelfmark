"""Serve users' avatar pictures.

The picture's address comes from the identity provider. The page may only load images from
Shelfmark itself, so the server fetches it, with the same checks as a book cover, except
that the identity provider's own server may be on a private network.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

from flask import Flask, Response, jsonify, session

from shelfmark.core.config import config as app_config
from shelfmark.core.image_cache import cover_cache_key, get_image_cache, raster_content_type

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from shelfmark.core.user_db import UserDB


def avatar_path(user: Mapping[str, Any]) -> str | None:
    """Return the path serving this user's picture, or None when they have none.

    The query part changes with the picture, so a browser does not keep showing the old one.
    """
    url = str(user.get("avatar_url") or "")
    if not url:
        return None
    version = hashlib.sha256(url.encode()).hexdigest()[:8]
    return f"/api/users/{int(user['id'])}/avatar?v={version}"


def register_avatar_routes(
    app: Flask,
    user_db: UserDB,
    *,
    login_required: Callable[[Callable[..., Any]], Callable[..., Any]],
) -> None:
    """Register the avatar endpoint."""

    @app.route("/api/users/<int:user_id>/avatar", methods=["GET"])
    @login_required
    def api_user_avatar(user_id: int) -> Response | tuple[Response, int]:
        """Return a user's picture. Users may load their own, admins anyone's."""
        missing = jsonify({"error": "No avatar"}), 404
        if session.get("db_user_id") != user_id and not session.get("is_admin"):
            return missing

        user = user_db.get_user(user_id=user_id)
        url = str((user or {}).get("avatar_url") or "")
        if not url:
            return missing

        cache = get_image_cache()
        # Apart from the cover entries, so the cover proxy, which any signed-in user can
        # ask for any URL, never serves a picture fetched from a private address.
        # The provider is part of the key, so changing it leaves behind whatever was
        # fetched while the old one was trusted.
        issuer = str(app_config.get("OIDC_DISCOVERY_URL", "") or "")
        key = f"avatar-{cover_cache_key(f'{issuer} {url}')}"
        image = cache.get(key)
        if image is None and not cache.has_failed(key):
            image = cache.fetch_and_cache(key, url, trusted_url=issuer)
            # A refused address is not recorded by the fetch, so record it here.
            if image is None and not cache.has_failed(key):
                cache.put_negative(key, transient=True)
        if image is None:
            return missing

        data = image[0]
        content_type = raster_content_type(data)
        if content_type is None:
            return missing

        response = app.response_class(response=data, status=200, mimetype=content_type)
        response.headers["Cache-Control"] = "private, max-age=86400"
        return response
