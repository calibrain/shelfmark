"""Apply the naming template to a folder that is already on disk.

``POST /api/library/rename`` previews, ``POST /api/library/rename/apply`` moves. Both
take the folder and read the metadata embedded in the files themselves (see
``shelfmark.core.library_rename``), which is why the preview is a separate call: a
rename cannot be undone by the app, so the list is shown before anything moves.

Admin only. It writes inside the container's filesystem, anywhere that is mounted, so
it is not something a ordinary user of the instance should be able to ask for.
"""

from __future__ import annotations

from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING

from flask import jsonify, request, session

from shelfmark.core import library_rename
from shelfmark.core.api_errors import exception_response
from shelfmark.core.logger import setup_logger
from shelfmark.download.fs import run_blocking_io

if TYPE_CHECKING:
    from collections.abc import Callable

    from flask import Flask
    from werkzeug.wrappers import Response

logger = setup_logger(__name__)

RENAME_PREVIEW_PATH = "/api/library/rename"
RENAME_APPLY_PATH = "/api/library/rename/apply"


def register_rename_routes(
    app: Flask,
    login_required: Callable[..., Callable[..., Response | tuple[Response, int]]],
    *,
    resolve_auth_mode: Callable[[], str],
) -> None:
    """Register the renaming pair.

    ``login_required`` is the app's decorator. ``resolve_auth_mode`` is called per
    request so a runtime patch of it still takes effect.
    """

    def admin_required(
        f: Callable[..., Response | tuple[Response, int]],
    ) -> Callable[..., Response | tuple[Response, int]]:
        """Require an authenticated admin session, the same way the system routes do."""

        @login_required
        @wraps(f)
        def decorated_function(*args: object, **kwargs: object) -> Response | tuple[Response, int]:
            if resolve_auth_mode() != "none" and not session.get("is_admin", False):
                return jsonify({"error": "Admin access required"}), 403
            return f(*args, **kwargs)

        return decorated_function

    def _folder_from_request() -> Path | tuple[Response, int]:
        """Read the folder out of the request body, or the error to answer with."""
        payload = request.get_json(silent=True)
        # A body of `["x"]`, `"x"` or `1` is valid JSON but not an object; reading
        # .get() on it would raise AttributeError and answer 500 instead of 400.
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            return jsonify({"error": "A JSON object is required"}), 400
        raw = payload.get("folder")
        if not isinstance(raw, str) or not raw.strip():
            return jsonify({"error": "A folder path is required"}), 400

        folder = Path(raw.strip()).expanduser()
        try:
            resolved = folder.resolve(strict=True)
        except ValueError, OSError, RuntimeError:
            # ValueError is what a path with an embedded NUL byte raises from resolve().
            return jsonify({"error": f"Folder not found: {raw.strip()}"}), 400

        if not resolved.is_dir():
            return jsonify({"error": f"Not a folder: {raw.strip()}"}), 400

        return resolved

    def _settings() -> tuple[str, str]:
        return library_rename.resolve_template(), library_rename.resolve_word_separator()

    @app.route(RENAME_PREVIEW_PATH, methods=["POST"])
    @admin_required
    def api_library_rename_preview() -> Response | tuple[Response, int]:
        """List what the template would rename in a folder, without touching it."""
        folder = _folder_from_request()
        if not isinstance(folder, Path):
            return folder

        template, word_separator = _settings()
        try:
            items = run_blocking_io(
                library_rename.plan_renames,
                folder,
                template=template,
                word_separator=word_separator,
            )
        except OSError as exc:
            logger.error_trace(f"Rename preview failed for {folder}: {exc}")
            return exception_response(exc, "Could not read that folder", show_detail=True)

        return jsonify(
            {
                "folder": str(folder),
                "template": template,
                "items": [item.as_dict(folder) for item in items],
                "counts": library_rename.summarise(items),
            }
        )

    @app.route(RENAME_APPLY_PATH, methods=["POST"])
    @admin_required
    def api_library_rename_apply() -> Response | tuple[Response, int]:
        """Rename the files the planner allows, and report what each one ended as."""
        folder = _folder_from_request()
        if not isinstance(folder, Path):
            return folder

        template, word_separator = _settings()
        try:
            items = run_blocking_io(
                library_rename.apply_renames,
                folder,
                template=template,
                word_separator=word_separator,
            )
        except OSError as exc:
            logger.error_trace(f"Rename failed for {folder}: {exc}")
            return exception_response(exc, "Could not rename in that folder", show_detail=True)

        return jsonify(
            {
                "folder": str(folder),
                "template": template,
                "items": [item.as_dict(folder) for item in items],
                "counts": library_rename.summarise(items),
            }
        )
