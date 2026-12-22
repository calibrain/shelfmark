"""abook.link release source plugin.

Searches the abook.link catalogue - an invite-only audiobook community whose
releases are Usenet posts - and, on download, unlocks the post (a "thank"),
builds the NZB from Usenet article headers and hands it to the configured
usenet download client with the archive password attached.

Includes:
- AbookLinkSource: catalogue search (audiobooks only; searching spends no unlocks)
- AbookLinkHandler: unlock, NZB assembly from NNTP headers, client submission
"""

from shelfmark.release_sources.abooklink import (
    handler as handler,
)
from shelfmark.release_sources.abooklink import (
    settings as settings,
)
from shelfmark.release_sources.abooklink import (
    source as source,
)
