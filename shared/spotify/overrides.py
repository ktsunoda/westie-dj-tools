"""Spotify track override workbook configuration."""

import re

from shared.track_overrides import SpreadsheetTrackOverrides, TrackOverridesError


TRACK_URL = re.compile(r"https://open\.spotify\.com/(?:intl-[a-zA-Z-]+/)?track/([A-Za-z0-9]{22})(?:[?#].*)?")


class TrackOverrides(SpreadsheetTrackOverrides):
    provider = "Spotify"
    spreadsheet_env = "SPOTIFY_SEARCH_SPREADSHEET_ID"
    track_url_header = "Spotify Track URL"
    metadata_key = "spotify_search_pair"

    def parse_track_url(self, url):
        match = TRACK_URL.fullmatch(url)
        return f"spotify:track:{match[1]}" if match else None
