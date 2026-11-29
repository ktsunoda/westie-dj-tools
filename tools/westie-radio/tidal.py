"""TIDAL catalog search and playlist operations for Westie Radio."""

import re
from urllib.parse import parse_qs, urlsplit

from shared.track_matching import credits_match, normalized, title_and_credits, title_key
from shared.track_overrides import SpreadsheetTrackOverrides


API_ROOT = "https://openapi.tidal.com/v2"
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
    track_url_header = "TIDAL Track URL"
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


class Tidal:
    name = "TIDAL"

    def __init__(self, request, playlist, country):
        self.request = request
        self.playlist = playlist
        self.country = country
        self.path = f"/playlists/{playlist}/relationships/items"

    def api(self, method, path, **options):
        return self.request(method, API_ROOT + path, **options)

    def search(self, artist, title, remix):
        source_title, guests = title_and_credits(title)
        source_title = with_version(source_title, remix)
        wanted = title_key(source_title)
        unqualified = not remix and not EXPLICIT_VERSION.search(wanted)
        response = self.api("GET", "/searchResults", params={
            "filter[query]": f"{artist} {source_title}",
            "countryCode": self.country,
            "include": "tracks,tracks.artists,tracks.albums",
        }).json()
        included = response.get("included", [])
        artists = {
            item["id"]: normalized(item["attributes"]["name"])
            for item in included if item["type"] == "artists"
        }
        albums = {item["id"]: item["attributes"]["title"]
                  for item in included if item["type"] == "albums"}
        tracks = {item["id"]: item for item in included if item["type"] == "tracks"}
        verified = VERIFIED_ORIGINALS.get((normalized(artist), wanted)) if unqualified and not guests else None
        matches = []
        for result in response["data"]:
            for link in result["relationships"]["tracks"]["data"]:
                track = tracks[link["id"]]
                attributes = track["attributes"]
                if "STREAM" not in attributes.get("availability", []):
                    continue
                candidate, candidate_guests = title_and_credits(attributes["title"])
                candidate = with_version(candidate, (attributes.get("version") or "").strip())
                album_names = [
                    albums[album["id"]]
                    for album in track["relationships"].get("albums", {}).get("data", [])
                    if album["id"] in albums
                ]
                if unqualified and album_names and all(ALTERNATE_RELEASE.search(name) for name in album_names):
                    continue
                names = {
                    artists[credit["id"]] for credit in track["relationships"]["artists"]["data"]
                    if credit["id"] in artists
                }
                if (title_key(candidate) == wanted and credits_match(artist, names)
                        and all(credits_match(guest, names) for guest in guests + candidate_guests)):
                    rank = (
                        bool(verified and attributes.get("isrc") == verified),
                        normalized(candidate) == normalized(source_title),
                    )
                    matches.append((rank, track["id"]))
        # max keeps the first equally ranked match, preserving TIDAL's relevance order.
        return max(matches, key=lambda match: match[0])[1] if matches else None

    def items(self):
        params = {"countryCode": self.country}
        seen = set()
        rows = []
        while True:
            page = self.api("GET", self.path, params=params).json()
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
