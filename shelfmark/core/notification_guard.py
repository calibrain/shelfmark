"""Keeps a user's own notification routes off non-public addresses.

A personal ntfy or gotify route names the server Shelfmark connects to, so any account could
aim it at loopback, the LAN or a sibling container. Checking the URL first is not enough: the
server can answer with a redirect, and its name can resolve to something else by the time
Apprise connects. So the address is checked where the connection is made, and redirects are
not followed. Routes the operator set are trusted and do not come through here.
"""

from __future__ import annotations

import importlib.util
import logging
from functools import cache
from typing import Any, cast

import requests

from shelfmark.download.network import (
    PublicNetworkSession,
    UnsafeDestinationError,
    hostname_resolves_publicly,
)

# Apprise's own logger, so a reason given here is reported with the route's other failures.
_apprise_logger = logging.getLogger("apprise")


def host_is_public(host: str) -> bool:
    """Whether every address ``host`` resolves to is a public one.

    A name that does not resolve passes: ``ntfy://topic`` has a topic where the host goes, and
    behind a proxy local DNS may not know public names. This is the early answer for a clear
    message. ``PublicNetworkSession`` is what holds if the name resolves differently later.
    """
    return hostname_resolves_publicly(host, allow_unresolved=True, use_custom_dns=True)


class _PublicRequests:
    """What a guarded plugin sees as ``requests``.

    Only what the ntfy and gotify plugins use, so one that starts sending some other way
    fails instead of going around the checks.
    """

    codes = requests.codes
    RequestException = requests.RequestException

    @staticmethod
    def post(url: str, **kwargs: Any) -> requests.Response:
        """``requests.post`` to public addresses only, without following redirects."""
        kwargs["allow_redirects"] = False
        # No exception for mirrors: one may be on the LAN, and any account can write a route.
        with PublicNetworkSession(allow_mirrors=False) as session:
            try:
                response = session.post(url, **kwargs)
            except UnsafeDestinationError as e:
                _apprise_logger.warning("%s", e)
                raise
        if response.is_redirect:
            _apprise_logger.warning(
                "The server answered with a redirect, which personal routes do not follow. "
                "Use the address it redirects to."
            )
        return response


@cache
def _guarded_class(plugin_class: type) -> type:
    """A copy of an Apprise plugin class whose requests go through ``_PublicRequests``.

    The plugins call ``requests.post`` themselves and take no session, so the copy comes from
    a second run of the plugin's module, with ``requests`` replaced in that one. The plugin
    Apprise uses for every other route stays as it is.
    """
    name = plugin_class.__module__
    spec = importlib.util.find_spec(name)
    if spec is None or spec.loader is None:
        msg = f"cannot restrict {name} to public addresses"
        raise RuntimeError(msg)
    module = cast("Any", importlib.util.module_from_spec(spec))
    spec.loader.exec_module(module)
    if getattr(module, "requests", None) is not requests:
        msg = f"cannot restrict {name} to public addresses: it does not use requests"
        raise RuntimeError(msg)
    module.requests = _PublicRequests
    return getattr(module, plugin_class.__name__)


def restrict_to_public_addresses(plugin: object) -> None:
    """Make an Apprise plugin that uses ``requests`` connect to public addresses only.

    Raises ``RuntimeError`` when that cannot be ensured, and the plugin must not be used.
    """
    cast("Any", plugin).__class__ = _guarded_class(type(plugin))
