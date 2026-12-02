"""Build Spotify contest playlists by division from DJ History."""
import argparse
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from functools import partial
from urllib.parse import quote

from shared.google_sheets import SPREADSHEETS_URL, batch_get_values, batch_update_raw_values
from shared.http_headers import retry_after_for_log
from shared.spotify import TrackOverrides, find_track
from shared.spotify.client import (
    append_playlist_items,
    playlist_item_batches,
    refresh_access_token,
    request_spotify,
)

DIVISIONS = {
    "Newcomer": ("newcomer",),
    "Novice": ("novice",),
    "Intermediate": ("intermediate",),
    "Advanced": ("advanced",),
    "All Star": ("all-star", "all star", "all-stars"),
    "Champions": ("champion", "champions", "champ"),
}
STATE = "'Spotify Sync State'"
FAILED = "'Failed Searches'"
PENDING_HEADER = "Pending Playlist Write"


class SyncError(Exception):
    pass


def load_playlist_ids(raw):
    if not raw:
        raise SyncError("Set SPOTIFY_PLAYLIST_IDS to a JSON object mapping divisions to playlist IDs.")
    try:
        playlists = json.loads(raw)
    except ValueError:
        raise SyncError("SPOTIFY_PLAYLIST_IDS must contain valid JSON.") from None
    if not isinstance(playlists, dict) or playlists.keys() != DIVISIONS.keys():
        raise SyncError("SPOTIFY_PLAYLIST_IDS must contain exactly the six division names.")
    for division, playlist_id in playlists.items():
        if not isinstance(playlist_id, str) or not re.fullmatch(r"[A-Za-z0-9]{22}", playlist_id):
            raise SyncError(f"SPOTIFY_PLAYLIST_IDS has an invalid playlist ID for {division}.")
    if len(set(playlists.values())) != len(DIVISIONS):
        raise SyncError("SPOTIFY_PLAYLIST_IDS must use a different playlist for each division.")
    return playlists


def cell_text(value):
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def build_lists(rows):
    lists = {division: [] for division in DIVISIONS}
    seen = {division: set() for division in DIVISIONS}
    labels = set()
    for artist, title, label in rows:
        if not isinstance(label, str):
            continue
        if label.strip():
            labels.add(label.strip())
        if not artist or not title:
            continue
        key = f"{cell_text(artist)} – {cell_text(title)}"
        for division, keywords in DIVISIONS.items():
            if key not in seen[division] and any(word in label.lower() for word in keywords):
                seen[division].add(key)
                lists[division].append([artist, title])
    return lists, sorted(labels, key=lambda label: label.encode("utf-16-be"))


def checked_json(response, operation):
    if not response.ok:
        if operation.startswith("Spotify") and response.status_code == 429:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            error = payload.get("error") if isinstance(payload, dict) else None
            reason = error.get("reason") if isinstance(error, dict) else None
            if not isinstance(reason, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", reason):
                reason = "unknown"
            delay = retry_after_for_log(response.headers)
            raise SyncError(
                f"{operation} failed (HTTP 429; reason={reason}; Retry-After={delay})."
            )
        if operation.startswith("Spotify") and response.status_code in (400, 401, 403) and (
            operation == "Spotify token refresh" or response.status_code in (401, 403)
        ):
            raise SyncError(
                f"{operation} failed (HTTP {response.status_code}). "
                "Check Spotify authorization, app access and playlist permissions."
            )
        raise SyncError(f"{operation} failed (HTTP {response.status_code}).")
    return response.json()


class Sheets:
    def __init__(self, session):
        self.session = session

    def request(self, spreadsheet, method, path, operation, **kwargs):
        url = f"{SPREADSHEETS_URL}/{spreadsheet}{path}"
        return checked_json(self.session.request(method, url, timeout=60, **kwargs), operation)

    def tabs(self, spreadsheet):
        data = self.request(spreadsheet, "GET", "", "Read Sheets tab names",
                            params={"fields": "sheets(properties(title))"})
        return {sheet["properties"]["title"] for sheet in data["sheets"]}

    def read(self, spreadsheet, ranges, *, render_option="UNFORMATTED_VALUE"):
        if not ranges:
            return []
        get = partial(self.request, spreadsheet, "GET", operation="Read Sheets values")
        return batch_get_values(get, ranges, render_option=render_option)

    def write(self, spreadsheet, values):
        if values:
            updates = [{"range": address, "values": rows} for address, rows in values.items()]
            response = batch_update_raw_values(
                partial(self.session.request, "POST"),
                f"{SPREADSHEETS_URL}/{spreadsheet}", updates, timeout=60,
            )
            checked_json(response, "Write Sheets values")

    def append_failures(self, spreadsheet, rows):
        if rows:
            self.request(
                spreadsheet, "POST", f"/values/{quote(FAILED + '!A:D', safe='')}:append",
                "Record Failed Searches", params={"valueInputOption": "RAW",
                                                   "insertDataOption": "INSERT_ROWS"},
                json={"values": rows},
            )


class Spotify:
    def __init__(self, session):
        self.session = session
        self.access_token = None

    def authorize(self):
        response = refresh_access_token(
            self.session.post, os.environ["SPOTIFY_CLIENT_ID"],
            os.environ["SPOTIFY_CLIENT_SECRET"], os.environ["SPOTIFY_REFRESH_TOKEN"],
        )
        self.access_token = checked_json(response, "Spotify token refresh")["access_token"]

    def request(self, method, path, operation, **kwargs):
        if self.access_token is None:
            self.authorize()
        return checked_json(
            request_spotify(
                self.session.request, method, path, access_token=self.access_token, **kwargs,
            ),
            operation,
        )

    def search(self, artist, title, *, duration_ms=None):
        def api(method, path, **kwargs):
            return self.request(method, path.lstrip("/"), "Spotify track search", **kwargs)

        artist = cell_text(artist)
        search_title = re.sub(r"\s*\(explicit\)$", "", title, flags=re.IGNORECASE).strip() or title
        return find_track(api, artist, search_title, "", duration_ms=duration_ms)

    def tail(self, playlist, count):
        path = f"playlists/{playlist}"

        def snapshot():
            return self.request("GET", path, "Spotify playlist snapshot",
                                params={"fields": "snapshot_id"})["snapshot_id"]

        def page(offset, limit):
            return self.request("GET", path + "/items", "Spotify playlist items",
                                params={"offset": offset, "limit": limit})

        before = snapshot()
        total = page(0, 1)["total"]
        offset = max(0, total - count)
        uris = []
        while offset < total:
            limit = min(50, total - offset)
            result = page(offset, limit)
            rows = result["items"]
            if result["total"] != total or len(rows) != limit:
                raise SyncError("Spotify playlist changed or returned an incomplete page.")
            uris.extend((row.get("item") or row.get("track") or {}).get("uri") for row in rows)
            offset += len(rows)
        if snapshot() != before:
            raise SyncError("Spotify playlist changed during the retry check. Run the check again.")
        return uris

    def add(self, playlist, tracks):
        api = partial(self.request, operation="Spotify playlist append")
        for batch in playlist_item_batches(tracks):
            append_playlist_items(api, playlist, batch)


def read_counters(state_rows):
    counters = {}
    for row_number, row in enumerate(state_rows[1:], start=2):
        if not row or row[0] not in DIVISIONS:
            continue
        division = row[0]
        try:
            value = float(row[1])
            if isinstance(row[1], bool) or not value.is_integer() or value < 1:
                raise ValueError
        except (IndexError, TypeError, ValueError):
            raise SyncError(f"{division} has an invalid saved row in Spotify Sync State.") from None
        if division in counters:
            raise SyncError(f"{division} has duplicate saved rows in Spotify Sync State.")
        counters[division] = (row_number, int(value))
    if missing := DIVISIONS.keys() - counters.keys():
        raise SyncError(f"Missing Spotify Sync State rows for {', '.join(sorted(missing))}.")
    return counters


def read_pending(state_rows):
    column = [row[2] if len(row) > 2 else "" for row in state_rows]
    header = column[0]
    if header != PENDING_HEADER:
        if any(value != "" for value in column):
            raise SyncError(f"Spotify Sync State column C is in use; reserve it for {PENDING_HEADER}.")
        return {}, False
    pending = {}
    for row_number, (row, value) in enumerate(zip(state_rows[1:], column[1:]), 2):
        if value == "":
            continue
        try:
            marker = json.loads(value)
            if (row[0] not in DIVISIONS or not isinstance(marker, dict)
                    or set(marker) != {"through_row", "tracks", "playlist", "fingerprint"}
                    or type(marker["through_row"]) is not int or marker["through_row"] < 2
                    or type(marker["tracks"]) is not int or marker["tracks"] < 0
                    or not re.fullmatch(r"[A-Za-z0-9]{22}", marker["playlist"])
                    or not re.fullmatch(r"[0-9a-f]{64}", marker["fingerprint"])):
                raise ValueError
        except (IndexError, TypeError, ValueError):
            raise SyncError(f"Invalid pending playlist write at Spotify Sync State!C{row_number}.") from None
        pending[row[0]] = marker
    return pending, True


def track_fingerprint(tracks):
    return hashlib.sha256(json.dumps(tracks, separators=(",", ":")).encode()).hexdigest()


def duration_milliseconds(value):
    if type(value) in (int, float) and 0 < value < 1:
        return round(value * 86_400_000)
    if isinstance(value, str) and re.fullmatch(r"\d+:[0-5]\d", value):
        minutes, seconds = map(int, value.split(":"))
        return (minutes * 60 + seconds) * 1000
    return None


def matching_duration(values):
    if not values:
        return None
    shortest, longest = min(values), max(values)
    if longest - shortest <= 1000:
        return (shortest + longest) // 2
    return None


def source_lists(sheets, source, *, durations=None):
    years = sorted(name for name in sheets.tabs(source)
                   if re.fullmatch(r"[0-9]{4}", name) and int(name) >= 2012)
    if not years:
        raise SyncError("The source spreadsheet has no year tabs from 2012 onward.")
    headers = sheets.read(source, [f"'{year}'!1:1" for year in years])
    competition_columns = []
    duration_columns = []
    ranges = []
    for year, header_rows in zip(years, headers):
        header = header_rows[0] if header_rows else []
        matches = [index for index, value in enumerate(header)
                   if isinstance(value, str) and value.strip().casefold() == "competition"]
        if len(matches) != 1:
            raise SyncError(f"Year tab {year} must have exactly one Competition header.")
        column = matches[0]
        competition_columns.append(column)
        duration_column = next((i for i, value in enumerate(header)
                                if isinstance(value, str) and value.strip().casefold() == "duration"), 0)
        duration_columns.append(duration_column)
        end = max(column, duration_column, 1) + 1
        letters = ""
        while end:
            end, remainder = divmod(end - 1, 26)
            letters = chr(ord("A") + remainder) + letters
        ranges.append(f"'{year}'!A2:{letters}")

    rows = []
    numeric_titles = []
    source_durations = []
    for year, column, duration_column, tab in zip(
        years, competition_columns, duration_columns, sheets.read(source, ranges)
    ):
        for index, row in enumerate(tab, 2):
            if len(row) <= column:
                continue
            artist, title = (row + [""])[:2]
            label = row[column]
            if artist and isinstance(label, str) and label.strip() and type(title) in (int, float):
                numeric_titles.append((len(rows), f"'{year}'!B{index}"))
            rows.append((artist, title, label))
            if durations is not None:
                value = row[duration_column] if 0 < duration_column < len(row) else None
                source_durations.append(duration_milliseconds(value))
    if numeric_titles:
        displayed = sheets.read(source, [address for _, address in numeric_titles],
                                render_option="FORMATTED_VALUE")
        for (index, _), cells in zip(numeric_titles, displayed):
            if cells and cells[0]:
                artist, _, label = rows[index]
                rows[index] = artist, cells[0][0], label
    if durations is not None:
        for (artist, title, label), duration in zip(rows, source_durations):
            if duration and artist and title and isinstance(label, str) and label.strip():
                durations.setdefault((cell_text(artist), cell_text(title).strip()), set()).add(duration)
    return build_lists(rows)


def resolve_track(spotify, artist, title, durations, lookup_override):
    title = cell_text(title).strip()
    duration_ms = matching_duration(durations.get((cell_text(artist), title), ()))
    uri = spotify.search(artist, title, duration_ms=duration_ms)
    if uri is None and lookup_override is not None:
        uri = lookup_override(cell_text(artist), title)
    return uri


def tail_overlap(pending, tail):
    """Length of longest ordered prefix of pending at the end of the playlist."""
    if not pending:
        return 0
    borders = [0] * len(pending)
    for index in range(1, len(pending)):
        size = borders[index - 1]
        while size and pending[index] != pending[size]:
            size = borders[size - 1]
        borders[index] = size + (pending[index] == pending[size])
    size = 0
    for uri in tail:
        while size and (size == len(pending) or uri != pending[size]):
            size = borders[size - 1]
        if uri == pending[size]:
            size += 1
    return size


def check_retry(spotify, playlist_ids, lists, previous, counters, durations, overrides, pending_writes):
    def read_override(artist, title):
        return overrides.load().get((artist, title))

    for division, old in zip(DIVISIONS, previous):
        _, last = counters[division]
        # Normal sync overwrites rebuilt rows in place without clearing the old tail.
        rows = lists[division] + old[len(lists[division]):]
        pending = [row for row in rows[last - 1:] if len(row) >= 2 and all(row[:2])]
        marker = pending_writes.get(division)
        if not pending and marker is None:
            logging.info("%s: no pending song rows (saved row %d)", division, last)
            continue
        resolved = [
            resolve_track(spotify, artist, title, durations, read_override if overrides else None)
            for artist, title, *_ in pending
        ]
        tracks = [uri for uri in resolved if uri]
        if marker is not None:
            logging.warning("%s: interrupted write recorded for %d tracks through row %d",
                            division, marker["tracks"], marker["through_row"])
            if (marker["playlist"] != playlist_ids[division]
                    or marker["through_row"] != len(rows) + 1
                    or marker["fingerprint"] != track_fingerprint(tracks)):
                logging.warning("%s: retry candidates differ from the recorded attempt; "
                                "the comparison cannot verify what previously landed", division)
        if not tracks:
            logging.warning("%s: %d pending songs, none resolved; no comparison possible",
                            division, len(pending))
            continue
        tail = spotify.tail(playlist_ids[division], len(tracks))
        overlap = tail_overlap(tracks, tail)
        needs_review = marker is not None or overlap or None in tail or len(tracks) != len(pending)
        log = logging.warning if needs_review else logging.info
        log("%s: %d/%d resolved tracks match the playlist tail in order "
            "(%d unresolved songs, %d unreadable playlist items)%s",
            division, overlap, len(tracks), len(pending) - len(tracks), tail.count(None),
            "; review before retrying" if needs_review else "")
    logging.info("Read-only check complete. No match does not prove a retry is safe.")


def sync(sheets, spotify, source, output, *, playlist_ids=None, check=False, summary=False,
         retry_check=False, overrides=None):
    if not (check or summary) and playlist_ids is None:
        raise SyncError("Spotify playlist targets are required for sync.")
    durations = {}
    lists, labels = source_lists(sheets, source, durations=durations)
    if summary:
        if labels:
            sheets.write(output, {"'Summary'!A1": [[label] for label in labels]})
        logging.info("Summary labels: %d", len(labels))
        return

    ranges = {division: f"'{division}'!A2:B" for division in DIVISIONS}
    state_range = "A:B" if check else "A:C"
    state_rows, *division_rows = sheets.read(output, [f"{STATE}!{state_range}", *ranges.values()])
    counters = read_counters(state_rows)
    pending_writes, has_pending_header = ({}, False) if check else read_pending(state_rows)
    if pending_writes and not retry_check:
        divisions = ", ".join(pending_writes)
        raise SyncError(f"Interrupted playlist write needs review for {divisions}; "
                        "run --retry-check before retrying.")
    for division, old in zip(DIVISIONS, division_rows):
        _, last = counters[division]
        prefix_length = last - 1
        if (len(lists[division]) < prefix_length
                or lists[division][:prefix_length] != old[:prefix_length]):
            raise SyncError(f"{division}: rebuilt rows through saved sheet row {last} differ "
                            "from the existing division tab. Review before syncing.")
        if check:
            logging.info("%s: saved row %d, %d rebuilt rows after it",
                         division, last, len(lists[division]) - prefix_length)
    if check:
        return
    if retry_check:
        return check_retry(spotify, playlist_ids, lists, division_rows, counters, durations,
                           overrides, pending_writes)

    # A formula can look empty in an unformatted values response.
    [column] = sheets.read(output, [f"{STATE}!C:C"], render_option="FORMULA")
    header = PENDING_HEADER if has_pending_header else ""
    if any(row and row[0] != (header if index == 0 else "")
           for index, row in enumerate(column)):
        raise SyncError(f"Spotify Sync State column C is in use; reserve it for {PENDING_HEADER}.")
    sheets.write(output, {ranges[division]: rows for division, rows in lists.items() if rows})
    # Re-read so existing tail rows are retained, as with Apps Script's in-place writes.
    refreshed = sheets.read(output, list(ranges.values()))
    for division, rows in zip(DIVISIONS, refreshed):
        state_row, last = counters[division]
        if last >= len(rows) + 1:
            logging.info("%s: no new rows", division)
            continue
        tracks, failures = [], []
        for row in rows[last - 1:]:
            if len(row) < 2 or not all(row[:2]):
                continue
            artist, title = row[:2]
            uri = resolve_track(spotify, artist, title, durations,
                                overrides.resolve_miss if overrides is not None else None)
            title = cell_text(title).strip()
            if uri:
                tracks.append(uri)
            else:
                failures.append([division, artist, title, datetime.now(timezone.utc).isoformat()])
        through_row = len(rows) + 1
        has_external_writes = bool(tracks or (failures and overrides is None))
        if has_external_writes:
            marker = json.dumps({
                "through_row": through_row,
                "tracks": len(tracks),
                "playlist": playlist_ids[division],
                "fingerprint": track_fingerprint(tracks),
            }, separators=(",", ":"))
            updates = {f"{STATE}!C{state_row}": [[marker]]}
            if not has_pending_header:
                updates[f"{STATE}!C1"] = [[PENDING_HEADER]]
            sheets.write(output, updates)
            has_pending_header = True
        if overrides is None:
            sheets.append_failures(output, failures)
        spotify.add(playlist_ids[division], tracks)
        if has_external_writes:
            # Checkpoint and marker clear must succeed together in one Sheets write.
            sheets.write(output, {f"{STATE}!B{state_row}:C{state_row}": [[through_row, ""]]})
        else:
            sheets.write(output, {f"{STATE}!B{state_row}": [[through_row]]})
        logging.info("%s: %d added, %d failed, saved row %d",
                     division, len(tracks), len(failures), len(rows) + 1)


def main():
    import requests
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.service_account import Credentials

    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="Compare saved prefixes without writing")
    modes.add_argument("--retry-check", action="store_true",
                       help="Compare pending tracks with playlist tails without writing")
    modes.add_argument("--summary", action="store_true", help="Refresh Summary only")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        playlist_ids = None
        if not (args.check or args.summary):
            playlist_ids = load_playlist_ids(os.environ.get("SPOTIFY_PLAYLIST_IDS"))
        credentials = Credentials.from_service_account_file(
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"],
            scopes=["https://www.googleapis.com/auth/spreadsheets"
                    + (".readonly" if args.retry_check else "")],
        )
        with AuthorizedSession(credentials) as google, requests.Session() as spotify:
            overrides = TrackOverrides.from_env(google) if playlist_ids else None
            matcher = Spotify(spotify)
            sync(Sheets(google), matcher, os.environ["SOURCE_SHEET_ID"],
                 os.environ["OUTPUT_SHEET_ID"], playlist_ids=playlist_ids,
                 check=args.check, summary=args.summary, retry_check=args.retry_check,
                 overrides=overrides)
    except KeyError as error:
        logging.error("Missing configuration or API response field: %s", error.args[0])
        return 1
    except SyncError as error:
        logging.error("%s", error)
        return 1
    except (GoogleAuthError, requests.RequestException, OSError, ValueError) as error:
        logging.error("Job failed during configuration, authorization or an API request (%s).",
                      type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
