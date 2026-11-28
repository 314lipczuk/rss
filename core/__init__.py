"""Data layer for the reader.

Import the repository modules directly::

    from core import articles, feeds, jobs, library, settings, tts, youtube
    from core.schema import init_db

Every entry point calls :func:`core.schema.init_db` once at start-up; it only
creates what is missing.
"""

from core import articles, feeds, jobs, library, settings, tts, youtube  # noqa: F401
from core.conn import DB_PATH, connect  # noqa: F401
from core.schema import init_db  # noqa: F401

__all__ = [
    "articles", "feeds", "jobs", "library", "settings", "tts", "youtube",
    "connect", "init_db", "DB_PATH",
]
