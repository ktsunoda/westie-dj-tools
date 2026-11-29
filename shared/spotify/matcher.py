"""Spotify catalog search adapter for the shared recording matcher."""

from shared.catalog_matching import match_track
from shared.track_matching import normalized


CATALOG_ARTIST_ALIASES = {
    "generation boys band": ("Boys Band Generation", "5ADNCw3WJaQXYaINuHP2gN"),
    "grace gaustad": ("Gaustad", "5MZxzpsn1zTTkiYwQ9Qz9b"),
    "kenny blues boss wayne": ('Kenny "Blue Boss" Wayne', "1X7dEf0PnxVCeaIfMXyanb"),
    "lostboycrow": ("Christopher Blair", "5PxCTrv3Y1xVACfngpt7D2"),
    "madilyn": ("Madilyn Bailey", "0NxhAEPOSeCg6vypFr7yjU"),
    "martha and the vandellas": ("Martha Reeves & The Vandellas", "1Pe5hlKMCTULjosqZ6KanP"),
    "mikolas josef": ("MIKOLAS", "6Kz7MXIUFMtp5Ts91lagtR"),
    "scott bradlees postmodern jukebox": ("Postmodern Jukebox", "5HYNPEO2NNBONQkp3Mvwvc"),
}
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
        duration_ms=duration_ms, catalog_aliases=CATALOG_ARTIST_ALIASES,
    )
