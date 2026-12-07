"""Spotify catalog search adapter for the shared recording matcher."""

from shared.catalog_matching import match_track
from shared.track_matching import normalized


def is_available(track):
    return (track.get("is_playable") is not False
            and bool(track.get("available_markets", True))
            and not track.get("restrictions"))


def track_query(title, artist, *, album=None):
    query = f"track:{title} artist:{artist}"
    return f"{query} album:{album}" if album else query


def find_track(api, artist, title, remix, *, duration_ms=None):
    def fetch(query):
        items = api(
            "GET", "/search", params={"q": query, "type": "track", "limit": 10},
        )["tracks"]["items"]
        return [item for item in items if is_available(item)]

    return match_track(
        fetch, track_query, artist, title, remix,
        duration_ms=duration_ms,
    )
