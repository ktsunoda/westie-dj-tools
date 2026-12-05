"""TIDAL catalog search and playlist operations for Westie Radio."""

import re
from urllib.parse import parse_qs, urlsplit

from shared.catalog_matching import match_track
from shared.track_matching import normalized, title_and_credits, title_key
from shared.track_overrides import SpreadsheetTrackOverrides


API_ROOT = "https://openapi.tidal.com/v2"
MAX_SEARCH_REQUESTS = 4
DURATION = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?")
ALTERNATE_RELEASE = re.compile(
    r"^(?:live (?:at|from|in) |the .+ remixes?\b)|"
    r"\b(?:live (?:at|from|in)|remixes|sped up|slowed down)\b", re.I
)
EXPLICIT_VERSION = re.compile(
    r"\b(?:live|mix|remix|edit|acoustic|version|slowed|sped up)\b", re.I
)
# TIDAL also has a later single with this exact title and no version label.
VERIFIED_ORIGINALS = {("earth, wind & fire", "september"): "USSM17800845"}


TIDAL_TRACK_URL = re.compile(
    r"https://(?:www\.|listen\.)?tidal\.com/(?:browse/)?track/([0-9]+)(?:[?#].*)?"
)


class TidalTrackOverrides(SpreadsheetTrackOverrides):
    provider = "TIDAL"
    spreadsheet_env = "TIDAL_SEARCH_SPREADSHEET_ID"
    track_url_header = "Tidal Track URL"
    metadata_key = "tidal_search_pair"

    def parse_track_url(self, url):
        match = TIDAL_TRACK_URL.fullmatch(url)
        return match[1] if match else None


def with_version(title, version):
    if version and not any(
        normalized(title).endswith(normalized(suffix))
        for suffix in (f" ({version})", f" [{version}]", f" - {version}")
    ):
        return f"{title} - {version}"
    return title


def track_query(title, artist, *, album=None):
    return " ".join(part for part in (artist, title, album) if part)


def duration_milliseconds(value):
    match = DURATION.fullmatch(value or "")
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return round((hours * 3600 + minutes * 60 + seconds) * 1000)


class Tidal:
    name = "TIDAL"

    def __init__(self, request, playlist, country):
        self.request = request
        self.playlist = playlist
        self.country = country
        self.path = f"/playlists/{playlist}/relationships/items"

    def api(self, method, path, **options):
        return self.request(method, API_ROOT + path, **options)

    def search(self, artist, title, remix, *, duration_ms=None):
        source_title, guests = title_and_credits(title)
        unqualified = not remix and not EXPLICIT_VERSION.search(source_title)
        preferred = VERIFIED_ORIGINALS.get((normalized(artist), title_key(source_title))) if unqualified and not guests else None
        requests = 0

        def fetch(query):
            nonlocal requests
            if requests >= MAX_SEARCH_REQUESTS:
                return []
            requests += 1
            return self.search_candidates(query, unqualified=unqualified)

        return match_track(
            fetch, track_query, artist, title, remix,
            duration_ms=duration_ms, preferred_recording=preferred,
        )

    def search_candidates(self, query, *, unqualified):
        response = self.api("GET", "/searchResults", operation="catalog search", params={
            "filter[query]": query,
            "countryCode": self.country,
            "include": "tracks,tracks.artists,tracks.albums",
        }).json()
        included = response.get("included", [])
        artists = {
            item["id"]: {"id": item["id"], "name": item["attributes"]["name"]}
            for item in included if item["type"] == "artists"
        }
        albums = {
            item["id"]: item["attributes"]["title"]
            for item in included if item["type"] == "albums"
        }
        tracks = {item["id"]: item for item in included if item["type"] == "tracks"}
        for result in response["data"]:
            for link in result["relationships"]["tracks"]["data"]:
                track = tracks[link["id"]]
                attributes = track["attributes"]
                if "STREAM" not in attributes.get("availability", []):
                    continue
                album_names = [
                    albums[album["id"]]
                    for album in track["relationships"].get("albums", {}).get("data", [])
                    if album["id"] in albums
                ]
                if unqualified and album_names and all(ALTERNATE_RELEASE.search(name) for name in album_names):
                    continue
                names = [
                    artists[credit["id"]] for credit in track["relationships"]["artists"]["data"]
                    if credit["id"] in artists
                ]
                if not names:
                    continue
                yield {
                    "uri": track["id"],
                    "name": with_version(attributes["title"], (attributes.get("version") or "").strip()),
                    "artists": names,
                    "album": {"name": album_names[0] if album_names else ""},
                    "external_ids": {"isrc": attributes.get("isrc")},
                    "explicit": attributes.get("explicit"),
                    "duration_ms": duration_milliseconds(attributes.get("duration")),
                }

    def items(self):
        params = {"countryCode": self.country}
        seen = set()
        rows = []
        while True:
            page = self.api("GET", self.path, operation="playlist items read", params=params).json()
            rows.extend(page["data"])
            next_link = page.get("links", {}).get("next")
            if not next_link:
                break
            cursor = parse_qs(urlsplit(next_link).query).get("page[cursor]", [None])[0]
            if not cursor or cursor in seen:
                raise ValueError("Invalid TIDAL pagination cursor")
            seen.add(cursor)
            params["page[cursor]"] = cursor
        occurrences = [row["meta"]["itemId"] for row in rows]
        if len(set(occurrences)) != len(occurrences):
            raise ValueError("Duplicate TIDAL playlist occurrence IDs")
        return occurrences, [row["id"] for row in rows]

    def append(self, ids):
        self.api("POST", self.path, json={
            "data": [{"type": "tracks", "id": track_id} for track_id in ids],
        })

    def remove(self, occurrences, ids):
        self.api("DELETE", self.path, json={
            "data": [
                {"type": "tracks", "id": track_id, "meta": {"itemId": occurrence}}
                for occurrence, track_id in zip(occurrences, ids)
            ],
        })
