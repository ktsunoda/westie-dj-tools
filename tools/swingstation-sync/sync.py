"""Refresh the Spotify playlist inventory and publish approved social sets."""

import argparse
import logging
import os
import re
import sys
from datetime import date
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import google.auth
import requests
from google.auth.transport.requests import AuthorizedSession

if __name__ == "__main__":
    # Direct script invocations put the tool directory on the import path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from shared.google_sheets import batch_update_raw_values

WORKBOOK_NAME = "SwingStation Sync"
TAB_NAME = "Spotify Playlists"
TAB = f"'{TAB_NAME}'"
LEGACY_HEADERS = ["Spotify Playlist ID", "Name", "Spotify URL", "Visibility", "Status", "Reason"]
HEADERS = [*LEGACY_HEADERS[:3], "Last synced snapshot ID", *LEGACY_HEADERS[3:]]
PAUSED, APPROVED, DONE, WARNING, ERROR, IGNORED = "⏸️", "▶️", "✅", "⚠️", "❌", "🚫"
BACKLOG = "🤔"
COLUMN_WIDTHS = (205, 285, 105, 180, 80, 72, 420)
VIEWS = (
    ("Needs Action", (PAUSED, WARNING, ERROR), "Nothing needs action"),
    ("Pending", (APPROVED, WARNING), "Nothing is pending"),
    ("Backlog", (BACKLOG,), "Nothing in the backlog"),
    ("On SwingStation", (DONE,), "Nothing on SwingStation yet"),
)
EVENT_MISSING = "Event not found: "
SPOTIFY = "https://api.spotify.com/v1"
SWINGSTATION = "https://www.swingstation.app/api/v1"
TIMEOUT = 30
TITLE = re.compile(
    r"^(?:(?P<year_first>\d{4})(?P<separator>[.-])(?P<month_first>\d{2})"
    r"(?P=separator)\s*(?P<day_last>\d{2})|"
    r"(?P<day_first>\d{2})\.(?P<month_last>\d{2})\.(?P<year_last>\d{4}))"
    r"\s+(?P<event>\S.*)$"
)


def parse_title(title):
    match = TITLE.fullmatch(title.strip())
    if not match:
        raise ValueError("Expected a playlist title starting with a date and event name")
    event = match["event"].strip()
    if re.match(r"^(?:[-~–—]|to)\s*\d|^\d{4}[.-]\d{2}[.-]", event, re.IGNORECASE):
        raise ValueError("Date ranges in playlist titles are unsupported")
    try:
        played = date(
            int(match["year_first"] or match["year_last"]),
            int(match["month_first"] or match["month_last"]),
            int(match["day_first"] or match["day_last"]),
        )
    except ValueError as exc:
        raise ValueError("Invalid calendar date in playlist title") from exc
    start_time = None
    suffix = re.search(r"\s+\((\d+:[^()]*)\)$", event)
    if suffix:
        time_match = re.fullmatch(r"(\d{1,2}):(\d{2})", suffix[1])
        if not time_match:
            raise ValueError("Use a 24-hour start time like (23:00)")
        hour, minute = map(int, time_match.groups())
        if hour > 23 or minute > 59:
            raise ValueError("Use a valid 24-hour start time like (23:00)")
        event = event[:suffix.start()]
        start_time = f"{hour:02d}:{minute:02d}"
    elif re.fullmatch(r"\(\d+:[^()]*\)", event):
        raise ValueError("Add an event name before the start time")
    return played, event, start_time


def normalize_name(name):
    return " ".join(name.casefold().split())


def checked_json(response, operation):
    if not response.ok:
        retry = response.headers.get("Retry-After")
        detail = f" (Retry-After: {retry} seconds)" if retry else ""
        raise RuntimeError(f"{operation} returned HTTP {response.status_code}{detail}")
    return response.json()


def list_owned_playlists(session, client_id, refresh_token):
    # The dedicated app was authorized with PKCE, so refresh uses its public client ID.
    token = checked_json(
        session.post(
            "https://accounts.spotify.com/api/token",
            data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh_token},
            timeout=TIMEOUT,
        ),
        "Spotify token refresh",
    )
    headers = {"Authorization": f"Bearer {token['access_token']}"}
    account = checked_json(
        session.get(f"{SPOTIFY}/me", headers=headers, timeout=TIMEOUT), "Spotify profile"
    )["id"]
    playlists = {}
    url = f"{SPOTIFY}/me/playlists?limit=50"
    while url:
        page = checked_json(
            session.get(url, headers=headers, timeout=TIMEOUT), "Spotify playlist listing"
        )
        for item in page["items"]:
            if item and item["owner"]["id"] == account:
                visibility = {True: "Public", False: "Private"}.get(item["public"], "Unknown")
                playlists[item["id"]] = [
                    item["name"], item["external_urls"]["spotify"], visibility, item.get("snapshot_id") or ""
                ]
        url = page["next"]
    return playlists


def filter_view_formula(statuses):
    conditions = ",".join(f'INDEX($F:$F,ROW())="{status}"' for status in statuses)
    return f"=OR({conditions})" if len(statuses) > 1 else f"={conditions}"


def view_formula(statuses, empty_message):
    condition = "+".join(f'({TAB}!F:F="{status}")' for status in statuses)
    return f'=IFNA(FILTER({TAB}!A:G,{condition}),"{empty_message}")'


def hide_snapshot_column(sheet_id):
    return {"updateDimensionProperties": {
        "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 3, "endIndex": 4},
        "properties": {"hiddenByUser": True},
        "fields": "hiddenByUser",
    }}


def workbook_setup_requests(sheet_id):
    requests = [
        {"updateSpreadsheetProperties": {
            "properties": {"title": WORKBOOK_NAME}, "fields": "title",
        }},
        {"updateSheetProperties": {
            "properties": {
                "sheetId": sheet_id,
                "title": TAB_NAME,
                "gridProperties": {"frozenRowCount": 1},
            },
            "fields": "title,gridProperties.frozenRowCount",
        }},
    ]
    for name, statuses, _ in VIEWS:
        if name not in {"Needs Action", "Backlog"}:
            continue
        formula = filter_view_formula(statuses)
        requests.append({"addFilterView": {"filter": {
            "title": name,
            "range": {"sheetId": sheet_id, "startRowIndex": 0, "startColumnIndex": 0,
                      "endColumnIndex": len(HEADERS)},
            "filterSpecs": [{
                "columnIndex": HEADERS.index("Status"),
                "filterCriteria": {"condition": {
                    "type": "CUSTOM_FORMULA",
                    "values": [{"userEnteredValue": formula}],
                }},
            }],
        }}})
    tabs = [(sheet_id, None)]
    view_ids = (candidate for candidate in range(len(VIEWS) + 1) if candidate != sheet_id)
    for name, statuses, empty_message in VIEWS:
        view_id = next(view_ids)
        requests.append({"addSheet": {"properties": {
            "sheetId": view_id, "title": name, "gridProperties": {"frozenRowCount": 1},
        }}})
        formula = view_formula(statuses, empty_message)
        tabs.append((view_id, formula))

    for tab_id, formula in tabs:
        header = {
            "values": [
                {"userEnteredValue": {"stringValue": title}, "userEnteredFormat": {
                    "textFormat": {"bold": True},
                    "backgroundColor": {"red": 0.85, "green": 0.90, "blue": 0.98},
                }}
                for title in HEADERS
            ],
        }
        rows = [header]
        if formula:
            rows.append({"values": [{"userEnteredValue": {"formulaValue": formula}}]})
        requests.append({"updateCells": {
            "start": {"sheetId": tab_id, "rowIndex": 0, "columnIndex": 0},
            "rows": rows,
            "fields": "userEnteredValue,userEnteredFormat",
        }})
        for column, width in enumerate(COLUMN_WIDTHS):
            requests.append({"updateDimensionProperties": {
                "range": {
                    "sheetId": tab_id, "dimension": "COLUMNS",
                    "startIndex": column, "endIndex": column + 1,
                },
                "properties": {"pixelSize": width},
                "fields": "pixelSize",
            }})
        requests.append(hide_snapshot_column(tab_id))
        status_range = {
            "sheetId": tab_id, "startRowIndex": 1, "startColumnIndex": 5, "endColumnIndex": 6,
        }
        requests.append({"repeatCell": {
            "range": status_range,
            "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
            "fields": "userEnteredFormat.horizontalAlignment",
        }})
        if formula is None:
            requests.append({"setDataValidation": {
                "range": status_range,
                "rule": {
                    "condition": {"type": "ONE_OF_LIST", "values": [
                        {"userEnteredValue": status}
                        for status in (PAUSED, APPROVED, WARNING, ERROR, BACKLOG, IGNORED, DONE)
                    ]},
                    "strict": True,
                    "showCustomUi": True,
                },
            }})
    return requests


class PlaylistSheet:
    def __init__(self, session, spreadsheet):
        self.session = session
        self.url = f"https://sheets.googleapis.com/v4/spreadsheets/{quote(spreadsheet, safe='')}"

    def initialize_empty_workbook(self):
        response = self.session.get(
            self.url,
            params={"fields": "sheets(properties(sheetId,title,sheetType,gridProperties))"},
            timeout=TIMEOUT,
        )
        sheets = checked_json(response, "Inspect workbook for first-run setup")["sheets"]
        if len(sheets) != 1 or sheets[0]["properties"].get("sheetType") != "GRID":
            raise RuntimeError("Workbook setup requires exactly one empty grid tab")
        properties = sheets[0]["properties"]
        title = "'" + properties["title"].replace("'", "''") + "'"
        response = self.session.get(
            f"{self.url}/values/{quote(title, safe='')}",
            params={"valueRenderOption": "FORMULA"},
            timeout=TIMEOUT,
        )
        if checked_json(response, "Check the entire tab for existing data").get("values"):
            raise RuntimeError("Workbook setup requires an empty tab")

        sheet_id = properties["sheetId"]
        grid = properties["gridProperties"]
        requests = workbook_setup_requests(sheet_id)
        for dimension, count, minimum in (
            ("ROWS", grid["rowCount"], 1000), ("COLUMNS", grid["columnCount"], len(HEADERS))
        ):
            if count < minimum:
                requests.insert(0, {"appendDimension": {
                    "sheetId": sheet_id, "dimension": dimension, "length": minimum - count,
                }})
        response = self.session.post(
            f"{self.url}:batchUpdate", json={"requests": requests}, timeout=TIMEOUT,
        )
        checked_json(response, "Initialize SwingStation Sync workbook")

    def migrate_snapshot_column(self):
        response = self.session.get(
            self.url, params={"fields": "sheets(properties(sheetId,title),filterViews)"},
            timeout=TIMEOUT,
        )
        sheets = checked_json(response, "Inspect workbook for snapshot migration")["sheets"]
        views = {name: (statuses, message) for name, statuses, message in VIEWS}
        requests = []
        for sheet in sheets:
            properties = sheet["properties"]
            name, sheet_id = properties["title"], properties["sheetId"]
            if name != TAB_NAME and name not in views:
                continue
            requests.extend([
                {"insertDimension": {
                    "range": {"sheetId": sheet_id, "dimension": "COLUMNS",
                              "startIndex": 3, "endIndex": 4},
                    "inheritFromBefore": True,
                }},
                {"updateCells": {
                    "start": {"sheetId": sheet_id, "rowIndex": 0, "columnIndex": 3},
                    "rows": [{"values": [{"userEnteredValue": {"stringValue": HEADERS[3]}}]}],
                    "fields": "userEnteredValue",
                }},
                hide_snapshot_column(sheet_id),
            ])
            if name in views:
                requests.append({"updateCells": {
                    "start": {"sheetId": sheet_id, "rowIndex": 1, "columnIndex": 0},
                    "rows": [{"values": [{"userEnteredValue": {
                        "formulaValue": view_formula(*views[name]),
                    }}]}],
                    "fields": "userEnteredValue",
                }})
            else:
                for view in sheet.get("filterViews", []):
                    if view.get("title") not in {"Needs Action", "Backlog"}:
                        continue
                    statuses, _ = views[view["title"]]
                    requests.append({"updateFilterView": {
                        "filter": {
                            "filterViewId": view["filterViewId"],
                            "filterSpecs": [{
                                "columnIndex": 5,
                                "filterCriteria": {"condition": {
                                    "type": "CUSTOM_FORMULA",
                                    "values": [{"userEnteredValue": filter_view_formula(statuses)}],
                                }},
                            }],
                        },
                        "fields": "filterSpecs",
                    }})
        response = self.session.post(
            f"{self.url}:batchUpdate", json={"requests": requests}, timeout=TIMEOUT,
        )
        checked_json(response, "Migrate SwingStation Sync snapshot column")

    def read(self, *, initialize=False):
        response = self.session.get(f"{self.url}/values/{quote(TAB + '!A:G', safe='')}", timeout=TIMEOUT)
        if initialize and response.status_code == 400:
            self.initialize_empty_workbook()
            return True, {}
        rows = checked_json(response, "Read Spotify Playlists tab").get("values", [])
        if initialize and not rows:
            self.initialize_empty_workbook()
            return True, {}
        if initialize and rows and rows[0] == LEGACY_HEADERS:
            self.migrate_snapshot_column()
            return self.read()
        if rows and rows[0] != HEADERS:
            raise RuntimeError("Spotify Playlists headers do not match the expected columns")
        by_id = {}
        for number, row in enumerate(rows[1:], 2):
            if not any(row):
                continue
            row = row + [""] * (len(HEADERS) - len(row))
            if not row[0] or row[0] in by_id:
                raise RuntimeError(f"Missing or duplicate Spotify playlist ID on row {number}")
            by_id[row[0]] = (number, row)
        return bool(rows), by_id

    def write(self, updates):
        if updates:
            response = batch_update_raw_values(
                self.session.post, self.url, updates, timeout=TIMEOUT,
            )
            checked_json(response, "Update Spotify Playlists tab")

    def insert_at_top(self, rows):
        if not rows:
            return
        response = self.session.get(
            self.url,
            params={"ranges": TAB, "fields": "sheets(properties(sheetId))"},
            timeout=TIMEOUT,
        )
        sheet = checked_json(response, "Find Spotify Playlists tab")["sheets"][0]["properties"]
        sheet_id = sheet["sheetId"]
        end_row = 1 + len(rows)
        columns = {"sheetId": sheet_id, "startColumnIndex": 0, "endColumnIndex": len(HEADERS)}
        # After insertion, the former first body row sits just below the new block.
        source = {**columns, "startRowIndex": end_row, "endRowIndex": end_row + 1}
        destination = {**columns, "startRowIndex": 1, "endRowIndex": end_row}
        response = self.session.post(
            f"{self.url}:batchUpdate",
            json={"requests": [
                {"insertDimension": {
                    "range": {
                        "sheetId": sheet_id, "dimension": "ROWS", "startIndex": 1, "endIndex": end_row,
                    },
                    "inheritFromBefore": False,
                }},
                *({"copyPaste": {
                    "source": source,
                    "destination": destination,
                    "pasteType": paste_type,
                }} for paste_type in (
                    "PASTE_FORMAT", "PASTE_DATA_VALIDATION", "PASTE_CONDITIONAL_FORMATTING",
                )),
                {"updateCells": {
                    "start": {"sheetId": sheet_id, "rowIndex": 1, "columnIndex": 0},
                    "rows": [
                        {"values": [{"userEnteredValue": {"stringValue": value}} for value in row]}
                        for row in rows
                    ],
                    "fields": "userEnteredValue",
                }},
            ]},
            timeout=TIMEOUT,
        )
        checked_json(response, "Insert and format new Spotify playlists")


def initial_status(title, visibility, get_events):
    if visibility == "Private":
        return IGNORED, "Private playlist"
    if visibility != "Public" or get_events is None:
        return PAUSED, ""

    try:
        _, event_name, _ = parse_title(title)
    except ValueError:
        if re.match(r"^\d{1,4}\s*[./-]\s*\d|^\d{8}(?:\s|$)", title.strip()):
            return PAUSED, "Check date format or event name in playlist title"
        return IGNORED, "No set date in title"

    matches = get_events().get(normalize_name(event_name), [])
    if not matches:
        return PAUSED, EVENT_MISSING + event_name
    if len(matches) > 1:
        return PAUSED, f"Multiple SwingStation events match: {event_name}"
    if matches[0]["type"] != "local event":
        return PAUSED, "Event type is not eligible for auto-approval"
    return APPROVED, ""


def refresh_inventory(sheet, playlists, get_auto_approval_events=None):
    _, existing = sheet.read(initialize=True)
    updates = []
    additions = []
    for playlist_id, metadata in playlists.items():
        title, url, visibility, snapshot = metadata
        if playlist_id in existing:
            number, row = existing[playlist_id]
            if row[1:3] != [title, url]:
                updates.append({"range": f"{TAB}!B{number}:C{number}", "values": [[title, url]]})
            if row[4] != visibility:
                updates.append({"range": f"{TAB}!E{number}", "values": [[visibility]]})
            # Existing published playlists are assumed current on their first observation.
            if row[5] == DONE and not row[3] and visibility == "Public" and snapshot:
                updates.append({"range": f"{TAB}!D{number}", "values": [[snapshot]]})
            continue
        status, reason = initial_status(title, visibility, get_auto_approval_events)
        additions.append([playlist_id, title, url, "", visibility, status, reason])
    sheet.write(updates)
    sheet.insert_at_top(additions)
    logging.info("Refreshed %d owned Spotify playlists, including %d new rows", len(playlists), len(additions))


def event_index(session):
    response = session.get(f"{SWINGSTATION}/events", timeout=TIMEOUT)
    events = checked_json(response, "List SwingStation events")["events"]
    by_name = {}
    for event in events:
        by_name.setdefault(normalize_name(event["name"]), []).append(event)
    return by_name


def publish(session, api_key, event, played, playlist_url, start_time=None, *, replace=False):
    if event["type"] not in {"local event", "convention"}:
        return ERROR, "Unsupported SwingStation event type"
    if (event["type"] == "convention" or replace) and start_time is None:
        return ERROR, "Add a start time to the playlist title, e.g. (23:00)"
    payload = {"spotify_url": playlist_url, "event_id": event["id"], "date": played.isoformat()}
    if start_time is not None:
        payload["start_time"] = start_time
    if replace:
        payload["replace"] = True
        try:
            preview = session.post(
                f"{SWINGSTATION}/sets?dry_run=true",
                headers={"Authorization": f"Bearer {api_key}"}, json=payload, timeout=120,
            )
        except (requests.Timeout, requests.ConnectionError):
            return WARNING, "Replacement preview unavailable. Will retry automatically."
        if preview.status_code == 429 or preview.status_code >= 500:
            return None
        if not preview.ok:
            return ERROR, f"SwingStation replacement preview failed (HTTP {preview.status_code})"
        try:
            plan = preview.json()
            sets = plan["sets"]
            if not isinstance(sets, list) or any(not isinstance(item, dict) for item in sets):
                raise ValueError("Invalid replacement sets")
        except (ValueError, KeyError, TypeError):
            return ERROR, "Invalid SwingStation replacement preview"
        if (len(sets) != 1 or sets[0].get("action") != "replaced"
                or not sets[0].get("id") or plan.get("removed")):
            return ERROR, "SwingStation could not match an existing set for replacement"
        expected_id = sets[0]["id"]
    try:
        response = session.post(
            f"{SWINGSTATION}/sets",
            headers={"Authorization": f"Bearer {api_key}"},
            json=payload,
            timeout=120 if replace else TIMEOUT,
        )
    except requests.Timeout:
        return WARNING, "Upload timed out. SwingStation may have received it. Will retry automatically."
    except requests.ConnectionError as exc:
        logging.warning("SwingStation upload deferred for %s (%s)", playlist_url, type(exc).__name__)
        return None
    if response.status_code in {200, 201} and replace:
        try:
            result = response.json()
            sets = result["sets"]
            if (isinstance(sets, list) and len(sets) == 1 and isinstance(sets[0], dict)
                    and sets[0].get("id") == expected_id and sets[0].get("action") == "replaced"
                    and not result.get("removed")):
                logging.info("SwingStation replaced existing set for %s", playlist_url)
                return DONE, ""
        except (ValueError, KeyError, TypeError):
            pass
        return ERROR, "SwingStation replacement did not confirm the existing set"
    if response.status_code == 201:
        logging.info("SwingStation published a new set for %s", playlist_url)
        return DONE, ""
    if response.status_code == 429 or response.status_code >= 500:
        logging.warning("SwingStation upload deferred for %s (HTTP %s)", playlist_url, response.status_code)
        return None
    try:
        error = response.json().get("error", {})
    except ValueError:
        error = {}
    code = error.get("code", "")
    if not replace and response.status_code == 409 and code == "already_uploaded":
        logging.info("SwingStation reported already_uploaded for %s", playlist_url)
        return DONE, ""
    if code == "event_not_found":
        return WARNING, EVENT_MISSING + event["name"]
    if code == "missing_field" and "start_time is required" in error.get("message", ""):
        return ERROR, "SwingStation requires a start time for convention socials"
    if code and re.fullmatch(r"[a-z0-9_]+", code):
        return ERROR, f"SwingStation upload failed: {code} (HTTP {response.status_code})"
    return ERROR, f"SwingStation upload failed (HTTP {response.status_code})"


def process_queue(sheet, session, api_key, playlists, get_events):
    _, rows = sheet.read()
    for playlist_id, (number, row) in rows.items():
        status = row[5]
        metadata = playlists.get(playlist_id)
        previous_snapshot = row[3]
        snapshot = metadata[3] if metadata else ""
        replacing = bool(previous_snapshot)
        changed = bool(snapshot and snapshot != previous_snapshot)
        if status == DONE:
            if not (replacing and changed and metadata[2] == "Public"):
                continue
        elif status not in {APPROVED, WARNING}:
            continue
        if metadata is None:
            outcome = ERROR, "Playlist is no longer in the owned Spotify inventory"
        elif metadata[2] != "Public":
            outcome = ERROR, "Make the playlist public before publishing"
        elif replacing and not snapshot:
            outcome = WARNING, "Spotify playlist snapshot unavailable. Will retry automatically."
        else:
            try:
                played, event_name, start_time = parse_title(metadata[0])
            except ValueError as exc:
                outcome = ERROR, str(exc)
            else:
                matches = get_events().get(normalize_name(event_name), [])
                if not matches:
                    outcome = WARNING, EVENT_MISSING + event_name
                elif len(matches) > 1:
                    outcome = ERROR, f"Multiple SwingStation events match: {event_name}"
                else:
                    outcome = publish(session, api_key, matches[0], played, metadata[1], start_time, replace=replacing)
                    if outcome is None:
                        logging.warning("Deferred playlist %r (Spotify ID %s)", metadata[0], playlist_id)
                        return
        title = metadata[0] if metadata is not None else row[1]
        new_status, new_reason = outcome
        if new_status == WARNING:
            logging.info("Playlist %r (Spotify ID %s) will retry: %s", title, playlist_id, new_reason)
        elif new_status == ERROR:
            logging.info("Playlist %r (Spotify ID %s) needs action: %s", title, playlist_id, new_reason)
        updates = []
        if new_status == DONE and snapshot and snapshot != previous_snapshot:
            updates.append({"range": f"{TAB}!D{number}", "values": [[snapshot]]})
        if list(outcome) != row[5:7]:
            updates.append({"range": f"{TAB}!F{number}:G{number}", "values": [list(outcome)]})
        if updates:
            sheet.write(updates)
            if new_status == DONE:
                logging.info("Marked playlist %r (Spotify ID %s) done", title, playlist_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory-only", action="store_true", help="Refresh Spotify and Sheets only")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    mode = os.getenv("AUTO_APPROVE", "false").strip().lower()
    if mode not in {"true", "false"}:
        raise SystemExit("AUTO_APPROVE must be true or false")
    try:
        spreadsheet = os.environ["SPOTIFY_PLAYLIST_SPREADSHEET_ID"]
        api_key = None if args.inventory_only else os.environ["SWINGSTATION_API_KEY"]
        client_id = os.environ["SPOTIFY_CLIENT_ID"]
        refresh_token = os.environ["SPOTIFY_REFRESH_TOKEN"]
        credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/spreadsheets"])
        with AuthorizedSession(credentials) as google_session, requests.Session() as session:
            sheet = PlaylistSheet(google_session, spreadsheet)
            playlists = list_owned_playlists(session, client_id, refresh_token)

            @lru_cache(maxsize=1)
            def get_events():
                return event_index(session)

            auto_approve = mode == "true" and not args.inventory_only
            refresh_inventory(sheet, playlists, get_events if auto_approve else None)
            if not args.inventory_only:
                process_queue(sheet, session, api_key, playlists, get_events)
    except KeyError as exc:
        raise SystemExit(f"Missing required configuration or response field: {exc}") from None
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    except requests.RequestException as exc:
        raise SystemExit(f"Service request failed: {type(exc).__name__}") from None


if __name__ == "__main__":
    main()
