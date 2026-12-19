"""Alexandria release source package - registers settings, source and handler on import."""

# Import to trigger registration
from shelfmark.release_sources.alexandria import handler as handler
from shelfmark.release_sources.alexandria import settings as settings
from shelfmark.release_sources.alexandria import source as source
