"""abook.link download handler - unlocks the post, builds the NZB, feeds the usenet client.

abook.link issues no NZBs: an unlocked post yields a search string and an
archive password. This handler finds the article headers in the newsgroup,
assembles the NZB and passes the bytes to the configured usenet download
client (SABnzbd or NZBGet) together with the archive password.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from shelfmark.core.config import config
from shelfmark.core.logger import setup_logger
from shelfmark.download.clients import (
    DownloadClient,
    get_client,
    list_configured_clients,
)
from shelfmark.download.clients.base_handler import DownloadRequest, ExternalClientHandler
from shelfmark.release_sources import register_handler
from shelfmark.release_sources.abooklink import nntp
from shelfmark.release_sources.abooklink.api import (
    AbookLinkApiError,
    AbookLinkClient,
    AbookLinkUnlockLimitError,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from threading import Event

    from shelfmark.core.models import DownloadTask

logger = setup_logger(__name__)


def _is_cancelled(cancel_flag: Event | None) -> bool:
    """True when the download was cancelled."""
    return cancel_flag is not None and cancel_flag.is_set()


def _clean_text(value: object) -> str:
    """Coerce a config value to a stripped string."""
    return str(value or "").strip()


def _extract_abook_id(value: str) -> str:
    """Accept a bare release id or an abook.link discussion URL."""
    text = _clean_text(value)
    if text.isdigit():
        return text
    match = re.search(r"/d/(\d+)", text)
    return match.group(1) if match else ""


def _coerce_port(value: object) -> int:
    """Valid NNTP port number, defaulting to 563 (accepts whole-number floats)."""
    port = _whole_number(value)
    if port is None or not 1 <= port <= 65535:
        return nntp.DEFAULT_PORT
    return port


def _whole_number(value: object) -> int | None:
    """Return ``value`` as an int when it is a finite whole number."""
    if isinstance(value, bool):
        return None
    try:
        number = float(str(value))
    except TypeError, ValueError:
        return None
    if not math.isfinite(number) or not number.is_integer():
        return None
    return int(number)


@register_handler("abooklink")
class AbookLinkHandler(ExternalClientHandler):
    """Handler for abook.link releases: unlock, build the NZB, submit to usenet client."""

    def _get_client(self, protocol: str) -> DownloadClient | None:
        return get_client(protocol)

    def _list_configured_clients(self) -> list[str]:
        return list_configured_clients()

    def _resolve_download(
        self,
        task: DownloadTask,
        status_callback: Callable[[str, str | None], None],
        cancel_flag: Event | None = None,
    ) -> DownloadRequest | None:
        """Unlock the post, assemble the NZB from Usenet headers, hand the bytes over.

        Every local prerequisite (settings, usenet client, cancellation) is checked
        before the unlock call, because an unlock spends the daily thank quota.
        """
        if _is_cancelled(cancel_flag):
            status_callback("cancelled", "Cancelled")
            return None
        completion_notice: str | None = None

        abook_id = _extract_abook_id(str(task.task_id or ""))
        if not abook_id:
            abook_id = _extract_abook_id(str(task.source_url or ""))
        if not abook_id:
            status_callback("error", "Missing abook.link release id")
            return None

        # Read one snapshot so a settings refresh between reads cannot pair the old
        # provider host with a newly saved password (or vice versa).
        settings = config.get_all()
        api_key = _clean_text(settings.get("ABOOKLINK_API_KEY", ""))
        if not api_key:
            status_callback("error", "abook.link API key is not configured")
            return None

        host = _clean_text(settings.get("ABOOKLINK_NNTP_HOST", ""))
        if not host:
            status_callback("error", "NNTP server is not configured in the abook.link settings")
            return None
        port = _coerce_port(settings.get("ABOOKLINK_NNTP_PORT", nntp.DEFAULT_PORT))
        use_ssl = settings.get("ABOOKLINK_NNTP_SSL", True) is not False
        username = _clean_text(settings.get("ABOOKLINK_NNTP_USER", ""))
        nntp_password = str(settings.get("ABOOKLINK_NNTP_PASS", "") or "")
        newsgroup = _clean_text(settings.get("ABOOKLINK_NEWSGROUP", "")) or nntp.DEFAULT_NEWSGROUP
        try:
            newsgroup = nntp.validate_group(newsgroup)
            nntp.validate_credentials(username, nntp_password)
        except nntp.NntpError as exc:
            status_callback("error", str(exc))
            return None

        if self._get_client("usenet") is None:
            status_callback(
                "error",
                "No usenet download client is configured - add SABnzbd or NZBGet in settings",
            )
            return None

        client = AbookLinkClient(api_key, cancel_flag=cancel_flag)
        status_callback("resolving", "Checking abook.link release")
        try:
            item = client.get_book(abook_id)
        except AbookLinkApiError as exc:
            if exc.code == "cancelled":
                status_callback("cancelled", "Cancelled")
            else:
                status_callback("error", f"abook.link lookup failed: {exc}")
            return None

        created_at = nntp.parse_iso_date(item.get("createdAt"))
        if created_at is None:
            status_callback("error", "abook.link release has no post date to search Usenet with")
            return None

        if _is_cancelled(cancel_flag):
            status_callback("cancelled", "Cancelled")
            return None

        status_callback("resolving", "Unlocking release (counts as a thank)")
        try:
            unlock = client.unlock_book(abook_id)
        except AbookLinkUnlockLimitError as exc:
            wait_s = exc.retry_after or 0
            when = (
                (datetime.now(UTC) + timedelta(seconds=wait_s))
                .astimezone()
                .strftime("%Y-%m-%d %H:%M")
                if wait_s
                else "when the rolling 24h window reopens"
            )
            status_callback("error", f"abook.link daily unlock limit reached - retry after {when}")
            return None
        except AbookLinkApiError as exc:
            if exc.code == "cancelled":
                status_callback("cancelled", "Cancelled")
            else:
                status_callback("error", f"abook.link unlock failed: {exc}")
            return None

        search_string = _clean_text(unlock.get("searchString"))
        password = str(unlock.get("password") or "")
        if not search_string:
            status_callback("error", "abook.link unlock returned no search string for this post")
            return None

        status_callback("resolving", "Searching Usenet headers")
        try:
            match = nntp.find_release(
                host=host,
                port=port,
                use_ssl=use_ssl,
                username=username,
                password=nntp_password,
                group=newsgroup,
                created_at=created_at,
                search_string=search_string,
                cancel_check=lambda: _is_cancelled(cancel_flag),
            )
        except nntp.NntpCancelledError:
            status_callback("cancelled", "Cancelled")
            return None
        except nntp.NntpError as exc:
            status_callback("error", f"Usenet header search failed: {exc}")
            return None

        results = match.files
        if not results:
            detail = (
                f" ({match.incomplete} matching Usenet file group(s) were incomplete)"
                if match.incomplete
                else ""
            )
            status_callback(
                "error",
                "No complete Usenet headers found around the post date"
                f"{detail} - the post may have aged out of your provider's retention",
            )
            return None
        if match.incomplete:
            completion_notice = (
                f"{match.incomplete} matching Usenet file group(s) were incomplete and omitted"
            )
            status_callback(
                "resolving",
                f"Warning: {match.incomplete} matching Usenet file group(s) were incomplete "
                "and left out of the NZB",
            )

        if _is_cancelled(cancel_flag):
            status_callback("cancelled", "Cancelled")
            return None

        try:
            nzb_bytes = nntp.build_nzb(results, newsgroup)
        except nntp.NntpError as exc:
            status_callback("error", f"Could not build the NZB: {exc}")
            return None
        if _is_cancelled(cancel_flag):
            status_callback("cancelled", "Cancelled")
            return None
        logger.info(
            "abook.link: built NZB for post %s (%d file(s), %d bytes) with password %s",
            abook_id,
            len(results),
            len(nzb_bytes),
            "attached" if password else "absent",
        )
        return DownloadRequest(
            url="",
            protocol="usenet",
            release_name=f"{task.title or 'Unknown'} [{abook_id}]",
            expected_hash=None,
            nzb_content=nzb_bytes,
            archive_password=password or None,
            completion_notice=completion_notice,
        )

    def cancel(self, task_id: str) -> bool:
        """Cancel an in-progress download."""
        logger.debug("Cancel requested for abook.link task: %s", task_id)
        return super().cancel(task_id)
