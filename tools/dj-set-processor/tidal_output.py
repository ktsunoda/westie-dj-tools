"""Create a public TIDAL playlist from a VirtualDJ set."""

import logging
import os
from functools import partial

from playlist_output import ReauthorizationRequired, playlist_title
from shared.http_retry import request_with_read_retries
from shared.tidal import MAX_PLAYLIST_APPEND_ITEMS, Tidal

LOGGER = logging.getLogger(__name__)
SETTINGS = ("TIDAL_CLIENT_ID", "TIDAL_REFRESH_TOKEN", "TIDAL_COUNTRY_CODE")
TOKEN_URL = "https://auth.tidal.com/v1/oauth2/token"
JSON_API = "application/vnd.api+json"


def log_api_error(response, operation, access_token):
    LOGGER.error("TIDAL %s failed (HTTP %s)", operation, response.status_code)
    try:
        payload = response.json()
    except ValueError:
        return
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not isinstance(errors, list):
        return
    for error in errors[:3]:
        if not isinstance(error, dict):
            continue
        source = error.get("source")
        fields = {
            "code": error.get("code"),
            "detail": error.get("detail"),
            "pointer": source.get("pointer") if isinstance(source, dict) else None,
            "id": error.get("id"),
        }
        summary = {
            key: value.replace(access_token, "[redacted]")[:400]
            for key, value in fields.items() if isinstance(value, str) and value
        }
        if summary:
            LOGGER.error("TIDAL %s error details %r", operation, summary)


class TidalPlaylist:
    def __init__(self, session, overrides=None):
        self.session = session
        self.overrides = overrides
        self.token = None

    def access_token(self):
        if self.token is not None:
            return self.token
        client_id, refresh_token, country = (os.environ.get(name) for name in SETTINGS)
        if not all((client_id, refresh_token, country)):
            LOGGER.error("TIDAL credentials or country code are incomplete")
            raise ValueError("Incomplete TIDAL configuration")
        response = self.session.post(TOKEN_URL, data={
            "grant_type": "refresh_token", "client_id": client_id,
            "refresh_token": refresh_token,
        }, timeout=30)
        if response.status_code in (400, 401):
            try:
                error = response.json().get("error")
            except ValueError:
                error = None
            if error == "invalid_grant":
                raise ReauthorizationRequired
        if not response.ok:
            LOGGER.error("TIDAL token refresh failed (HTTP %s)", response.status_code)
        response.raise_for_status()
        tokens = response.json()
        if tokens.get("refresh_token") and tokens["refresh_token"] != refresh_token:
            LOGGER.error("TIDAL rotated its refresh token; reconnect and update TIDAL_REFRESH_TOKEN")
            raise ReauthorizationRequired
        self.token = tokens["access_token"]
        return self.token

    def request(self, method, url, *, operation="playlist item append", **options):
        token = self.access_token()
        send = partial(self.session.request, method, url, headers={
            "Authorization": f"Bearer {token}",
            "Accept": JSON_API, "Content-Type": JSON_API,
        }, timeout=30, **options)
        response = request_with_read_retries(send, method, label=f"TIDAL {operation}", logger=LOGGER)
        if not response.ok:
            log_api_error(response, operation, token)
        response.raise_for_status()
        return response

    def __call__(self, playlist, tracks, *, before_write):
        catalog = Tidal(self.request, None, os.environ.get("TIDAL_COUNTRY_CODE"))
        ids = []
        cache = {}
        eligible = 0
        for track in tracks:
            artist, title, remix = (track.get(field, "").strip() for field in ("artist", "title", "remix"))
            if not artist or not title:
                continue
            eligible += 1
            duration = track.get("duration_seconds")
            duration_ms = round(duration * 1000) if duration is not None else None
            key = (artist, title, remix, duration_ms)
            if key not in cache:
                track_id = catalog.search(artist, title, remix, duration_ms=duration_ms)
                if track_id is None and self.overrides is not None:
                    track_id = self.overrides.resolve_miss(artist, title)
                cache[key] = track_id
            if cache[key] is not None:
                ids.append(cache[key])
        if not ids:
            LOGGER.error("TIDAL found no matching tracks (%s unmatched)", eligible)
            raise ValueError("TIDAL found no matching tracks")

        before_write()
        playlist_id = catalog.create_playlist(playlist_title(playlist, tracks), access_type="PUBLIC")
        destination = Tidal(self.request, playlist_id, catalog.country)
        for start in range(0, len(ids), MAX_PLAYLIST_APPEND_ITEMS):
            destination.append(ids[start:start + MAX_PLAYLIST_APPEND_ITEMS])
        LOGGER.info("TIDAL playlist created (%s added, %s unmatched)", len(ids), eligible - len(ids))
