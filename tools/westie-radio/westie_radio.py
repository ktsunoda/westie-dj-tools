"""Sync appended VirtualDJ plays to a rolling Spotify playlist."""

import argparse
import json
import logging
import os
import re
from collections import Counter
from datetime import datetime
from functools import partial
from time import monotonic, sleep

from shared.google_drive import download_text, iter_folder_files
from shared.http_headers import retry_after_for_log
from shared.http_retry import READ_RETRIES, RETRYABLE_READ_STATUSES, request_with_read_retries
from shared.spotify import TrackOverrides, find_track
from shared.spotify.client import (
    append_playlist_items,
    is_invalid_grant,
    refresh_access_token,
    request_spotify,
)
from shared.virtualdj import parse_m3u
from shared.tidal import MAX_PLAYLIST_APPEND_ITEMS, Tidal, TidalTrackOverrides

LOG = logging.getLogger(__name__)
HISTORY_NAME = re.compile(r"\d{4}-\d{2}-\d{2}\.m3u", re.IGNORECASE)
LIMIT = 200


class SyncError(Exception):
    pass


class HttpError(SyncError):
    def __init__(self, service, method, status, *, retry_after=None):
        message = f"{service} {method} returned HTTP {status}"
        if retry_after is not None:
            message += f" (Retry-After={retry_after})"
        super().__init__(message)
        self.status = status


def request_error_types(error):
    # Requests and urllib3 can wrap failures in exception arguments or reason.
    pending = [error]
    seen = set()
    details = []
    while pending and len(seen) < 8:
        current = pending.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        detail = type(current).__name__
        if isinstance(current, OSError) and type(current.errno) is int:
            detail += f"[errno={current.errno}]"
        details.append(detail)
        nested = (current.__cause__ or current.__context__, getattr(current, "reason", None), *current.args)
        pending.extend(item for item in nested if isinstance(item, BaseException))
    return " -> ".join(details)


def request(session, service, method, url, *, timeout=30, operation=None, **kwargs):
    # Keep request URLs, response bodies and credentials out of errors and logs.
    label = f"{service} {operation}" if operation else service
    send = partial(session.request, method, url, timeout=timeout, **kwargs)
    started = monotonic()
    try:
        response = request_with_read_retries(send, method, label=label, logger=LOG)
    except Exception as error:
        elapsed = monotonic() - started
        raise SyncError(
            f"{label} {method} request failed after {elapsed:.2f}s ({request_error_types(error)})"
        ) from None
    if service == "Spotify token" and is_invalid_grant(response):
        raise SyncError(
            "Spotify authorization expired or was revoked. "
            "Reconnect Westie Radio and update SPOTIFY_REFRESH_TOKEN in Render."
        )
    if not 200 <= response.status_code < 300:
        retry_after = None
        if response.status_code == 429:
            retry_after = retry_after_for_log(response.headers)
        raise HttpError(label, method, response.status_code, retry_after=retry_after)
    return response


class Drive:
    def __init__(self, reader, writer, folder, checkpoint):
        self.reader = reader
        self.writer = writer
        self.folder = folder
        self.checkpoint = checkpoint

    def histories(self):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", self.folder):
            raise SyncError("Invalid history folder ID")
        get = partial(request, self.reader, "Drive history listing", "GET")
        files = iter_folder_files(
            get, self.folder, "id,name,modifiedTime,mimeType,resourceKey", page_size=1000,
        )
        return [
            item for item in files
            if HISTORY_NAME.fullmatch(item["name"])
            and not item["mimeType"].startswith("application/vnd.google-apps.")
        ]

    def download(self, item):
        get = partial(request, self.reader, "Drive history download", "GET")
        return download_text(get, item["id"], resource_key=item.get("resourceKey"))

    def load(self):
        get = partial(request, self.reader, "Drive checkpoint read", "GET")
        return json.loads(download_text(get, self.checkpoint))

    def save(self, state):
        request(
            self.writer, "Drive checkpoint write", "PATCH",
            f"https://www.googleapis.com/upload/drive/v3/files/{self.checkpoint}",
            params={"uploadType": "media", "supportsAllDrives": "true"},
            headers={"Content-Type": "application/json"},
            data=json.dumps(state).encode(),
        )


class Spotify:
    def __init__(self, session, playlist):
        self.session = session
        self.playlist = playlist
        self.path = f"/playlists/{playlist}"

    def api(self, method, path, **kwargs):
        send = partial(request, self.session, "Spotify")
        return request_spotify(send, method, path, **kwargs).json()

    def search(self, artist, title, remix):
        return find_track(self.api, artist, title, remix)

    def snapshot(self):
        return self.api("GET", self.path, params={"fields": "snapshot_id"})["snapshot_id"]

    def items(self):
        for attempt in range(READ_RETRIES + 1):
            snapshot = self.snapshot()
            uris = []
            while True:
                page = self.api("GET", self.path + "/items", params={"limit": 50, "offset": len(uris)})
                uris.extend((row.get("item") or {}).get("uri") for row in page["items"])
                if not page["next"]:
                    if len(uris) != page["total"]:
                        reason = f"read {len(uris)} entries; Spotify reported {page['total']}"
                    elif self.snapshot() != snapshot:
                        reason = "snapshot changed"
                    else:
                        if attempt:
                            LOG.info("Spotify playlist pagination recovered after %s retries", attempt)
                        return snapshot, uris
                    break
                if not page["items"]:
                    reason = "empty intermediate page"
                    break
            if attempt < READ_RETRIES:
                LOG.warning("Spotify playlist pagination inconsistent (%s); restarting from page one", reason)
                sleep(attempt + 1)
        raise SyncError(f"Spotify playlist pagination remained inconsistent ({reason})")

    def append(self, uris):
        append_playlist_items(self.api, self.playlist, uris)

    def remove(self, snapshot, uris):
        return self.api("DELETE", self.path + "/items", json={
            "snapshot_id": snapshot, "items": [{"uri": uri} for uri in uris],
        })["snapshot_id"]


def checkpoint(drive, playlist):
    state = drive.load()
    if state == {}:
        return {"playlist": playlist, "positions": {}}
    if (
        not isinstance(state, dict)
        or state.get("playlist") != playlist
        or not isinstance(state.get("positions"), dict)
        or any(type(n) is not int or n < 0 for n in state["positions"].values())
    ):
        raise SyncError("Checkpoint is invalid or belongs to another playlist")
    return state


def finish(drive, state):
    pending = state.pop("pending")
    if pending["kind"] == "append":
        state["positions"][pending["file"]] = pending["position"]
    drive.save(state)


def spotify_trim_complete(expected, current):
    if current == expected:
        return True
    if len(current) > LIMIT:
        return False
    LOG.warning(
        "Accepted Spotify trim within playlist limit (expected %s, observed %s)",
        len(expected), len(current),
    )
    return True


def reconcile(drive, destination, state, *, name="Spotify"):
    if "pending" not in state:
        return
    pending = state["pending"]
    occurrences, current = destination.items()
    if name == "Spotify" and pending["kind"] == "trim":
        complete = spotify_trim_complete(pending["after"], current)
    else:
        complete = current == pending["after"] and (
            "after_occurrences" not in pending or occurrences == pending["after_occurrences"]
        )
    if not complete:
        raise SyncError(f"Pending {name} write needs review")
    finish(drive, state)
    LOG.info("Reconciled a pending %s write", name)


def send_pending(drive, state, send, *args):
    drive.save(state)
    try:
        return send(*args)
    except HttpError as error:
        if error.status in {400, 401, 403, 404, 409, 429}:
            del state["pending"]
            drive.save(state)
        raise


def trim(drive, spotify, state, counts):
    snapshot, current = spotify.items()
    while len(current) > LIMIT:
        excess = min(len(current) - LIMIT, 100)
        targets = list(dict.fromkeys(uri for uri in current[:excess] if uri))
        if not targets:
            raise SyncError("Spotify's oldest entries have no removable URI")
        expected = [uri for uri in current if uri not in targets]
        state["pending"] = {"kind": "trim", "after": expected}
        trim_snapshot = send_pending(drive, state, spotify.remove, snapshot, targets)
        snapshot, updated = spotify.items()
        if not spotify_trim_complete(expected, updated) and (
            snapshot != trim_snapshot
            or len(updated) >= len(current)
            or [uri for uri in updated if uri not in targets] != expected
        ):
            raise SyncError("Spotify trim result needs review")
        finish(drive, state)
        counts["removed"] += len(current) - len(updated)
        current = updated


def trim_tidal(drive, destination, state, counts):
    occurrences, current = destination.items()
    while len(current) > LIMIT:
        excess = min(len(current) - LIMIT, 100)
        state["pending"] = {
            "kind": "trim", "after": current[excess:],
            "after_occurrences": occurrences[excess:],
        }
        send_pending(drive, state, destination.remove, occurrences[:excess], current[:excess])
        reconcile(drive, destination, state, name="TIDAL")
        counts["removed"] += excess
        occurrences, current = destination.items()


def sync(drive, destination, *, overrides=None, tidal=False):
    state = checkpoint(drive, destination.playlist)
    reconcile(drive, destination, state, name="TIDAL" if tidal else "Spotify")
    files = drive.histories()
    if not files:
        LOG.info("No matching history file")
        return
    item = max(files, key=lambda f: (datetime.fromisoformat(f["modifiedTime"].replace("Z", "+00:00")), f["id"]))
    plays = parse_m3u(drive.download(item))
    file_id = item["id"]
    last = state["positions"].get(file_id, 0)
    if last > len(plays):
        raise SyncError("History file is shorter than its checkpoint")

    counts = Counter(added=0, removed=0, unmatched=0, missing_metadata=0, search_failed=0)
    batch = []
    batch_size = MAX_PLAYLIST_APPEND_ITEMS if tidal else 100
    handled = last

    def flush():
        if batch:
            _, before = destination.items()
            state["pending"] = {
                "kind": "append", "file": file_id, "position": handled,
                "after": before + batch,
            }
            send_pending(drive, state, destination.append, batch)
            if tidal:
                reconcile(drive, destination, state, name="TIDAL")
            else:
                finish(drive, state)
            counts["added"] += len(batch)
            batch.clear()
        elif handled != state["positions"].get(file_id, 0):
            state["positions"][file_id] = handled
            drive.save(state)

    for entry in plays[last:]:
        position = entry["position"]
        artist = entry.get("artist", "").strip()
        title = entry.get("title", "").strip()
        remix = entry.get("remix", "").strip()
        if not artist or not title:
            handled = position
            counts["missing_metadata"] += 1
            continue
        try:
            duration = entry.get("duration_seconds")
            if tidal and duration is not None and 0 < duration < float("inf"):
                uri = destination.search(artist, title, remix, duration_ms=round(duration * 1000))
            else:
                uri = destination.search(artist, title, remix)
        except (SyncError, ValueError, KeyError, TypeError) as error:
            if tidal or (isinstance(error, HttpError) and error.status in RETRYABLE_READ_STATUSES):
                flush()
                provider = "TIDAL" if tidal else "Spotify"
                reason = str(error) if isinstance(error, SyncError) else "invalid response"
                raise SyncError(f"{provider} search failed ({reason}). The unhandled play will be retried.") from None
            handled = position
            counts["search_failed"] += 1
            LOG.warning("Search failed (%s)", str(error) if isinstance(error, SyncError) else "invalid response")
            continue
        handled = position
        if uri is None and overrides is not None:
            uri = overrides.resolve_miss(artist, title)
        if uri:
            batch.append(uri)
        else:
            counts["unmatched"] += 1
        if len(batch) == batch_size:
            flush()
    flush()
    trim_playlist = trim_tidal if tidal else trim
    trim_playlist(drive, destination, state, counts)
    LOG.info("Sync finished: %s", " ".join(f"{key}={value}" for key, value in counts.items()))


def seed(drive, playlist):
    state = checkpoint(drive, playlist)
    if state["positions"] or "pending" in state:
        raise SyncError("Seeding requires a fresh checkpoint")
    state["positions"] = {item["id"]: len(parse_m3u(drive.download(item))) for item in drive.histories()}
    drive.save(state)
    LOG.info("Seeded positions for %s history files", len(state["positions"]))


def main():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.service_account import Credentials
    from requests import Session

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", choices=["sync", "seed", "check-drive"], default="sync")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        credentials = os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
        base_scope = "https://www.googleapis.com/auth/drive"
        with (
            AuthorizedSession(Credentials.from_service_account_file(credentials, scopes=[base_scope + ".readonly"]), refresh_timeout=30) as reader,
            AuthorizedSession(Credentials.from_service_account_file(credentials, scopes=[base_scope]), refresh_timeout=30) as writer,
            Session() as session,
        ):
            drive = Drive(reader, writer, os.environ["VDJ_HISTORY_GOOGLE_DRIVE_FOLDER_ID"], os.environ["DRIVE_CHECKPOINT_FILE_ID"])
            if args.mode == "check-drive":
                files = drive.histories()
                if files:
                    parse_m3u(drive.download(files[0]))
                original = drive.load()
                drive.save(original)
                if drive.load() != original:
                    raise SyncError("Drive checkpoint read-back differed")
                LOG.info("Drive checkpoint read and write verified, matching history files=%s", len(files))
                return 0
            provider = os.environ.get("WESTIE_RADIO_PROVIDER", "spotify")
            if provider not in {"spotify", "tidal"}:
                raise SyncError("WESTIE_RADIO_PROVIDER must be spotify or tidal")
            playlist = os.environ["TIDAL_PLAYLIST_ID" if provider == "tidal" else "SPOTIFY_PLAYLIST_ID"]
            if args.mode == "seed":
                seed(drive, playlist)
                return 0
            if provider == "tidal":
                saved = os.environ["TIDAL_REFRESH_TOKEN"]
                response = request(session, "TIDAL token", "POST",
                                   "https://auth.tidal.com/v1/oauth2/token", data={
                    "client_id": os.environ["TIDAL_CLIENT_ID"],
                    "grant_type": "refresh_token", "refresh_token": saved,
                }).json()
                if response.get("refresh_token") and response["refresh_token"] != saved:
                    raise SyncError("TIDAL rotated its refresh token. Reauthorize and update TIDAL_REFRESH_TOKEN.")
                session.headers.update({
                    "Authorization": f"Bearer {response['access_token']}",
                    "Accept": "application/vnd.api+json",
                    "Content-Type": "application/vnd.api+json",
                })
                overrides = TidalTrackOverrides.from_env(writer)
                sync(drive, Tidal(partial(request, session, "TIDAL"), playlist,
                                  os.environ["TIDAL_COUNTRY_CODE"]), overrides=overrides, tidal=True)
                return 0
            post = partial(request, session, "Spotify token", "POST")
            token = refresh_access_token(
                post, os.environ["SPOTIFY_CLIENT_ID"],
                os.environ["SPOTIFY_CLIENT_SECRET"], os.environ["SPOTIFY_REFRESH_TOKEN"],
            ).json()["access_token"]
            session.headers["Authorization"] = f"Bearer {token}"
            overrides = TrackOverrides.from_env(writer)
            sync(drive, Spotify(session, playlist), overrides=overrides)
        return 0
    except SyncError as error:
        LOG.error("%s", error)
    except KeyError:
        LOG.error("Required configuration or API field is missing")
    except Exception as error:
        LOG.error("Sync failed (%s)", type(error).__name__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
