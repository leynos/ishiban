"""Static status feed exported from the retained observation read model.

For example, ``build_status_feed`` shapes one snapshot into the allowlisted
``latest.json`` document, and ``write_feed_files`` replaces it atomically.
"""

from ishiban.status_feed.builder import FeedOptions, build_status_feed
from ishiban.status_feed.files import FEED_JSON_NAME, FEED_PAGE_NAME, write_feed_files
from ishiban.status_feed.model import StatusFeed
from ishiban.status_feed.page import render_feed_page

__all__ = [
    "FEED_JSON_NAME",
    "FEED_PAGE_NAME",
    "FeedOptions",
    "StatusFeed",
    "build_status_feed",
    "render_feed_page",
    "write_feed_files",
]
