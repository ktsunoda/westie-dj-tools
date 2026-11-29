"""Read track overrides and record search misses in a shared Google Sheet."""

import hashlib
import json
import os
from datetime import datetime, timezone

TAB = "Track Overrides"
STATUS_HEADER = "Status"
LAST_ACCESSED_HEADER = "Last Accessed"
OPTIONAL_HEADERS = (STATUS_HEADER, LAST_ACCESSED_HEADER)


class TrackOverridesError(ValueError):
    """The shared override workbook could not be read or updated."""


class SpreadsheetTrackOverrides:
    provider = None
    spreadsheet_env = None
    track_url_header = None
    metadata_key = None

    def parse_track_url(self, url):
        raise NotImplementedError

    def __init__(self, session, spreadsheet_id):
        self.session = session
        self.url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}"
        self.sheet_id = None
        self.columns = {}
        self.mapping = {}
        self.pairs = set()
        self.accessed_rows = {}

    @classmethod
    def from_env(cls, session):
        workbook_id = os.environ.get(cls.spreadsheet_env)
        return cls(session, workbook_id) if workbook_id else None

    def load(self, *, refresh=False):
        if self.sheet_id is not None and not refresh:
            return self.mapping
        response = self.session.get(self.url, params={
            "ranges": f"'{TAB}'",
            "fields": "sheets(properties(sheetId,title),data(rowData(values(formattedValue))))",
        }, timeout=30)
        if not response.ok:
            raise TrackOverridesError(f"Reading {TAB} returned HTTP {response.status_code}")
        sheets = response.json().get("sheets", [])
        if len(sheets) != 1 or sheets[0]["properties"]["title"] != TAB:
            raise TrackOverridesError(f"Expected a tab named {TAB}")
        sheet = sheets[0]
        rows = [
            [cell.get("formattedValue", "") for cell in row.get("values", [])]
            for row in sheet["data"][0].get("rowData", [])
        ]
        header = rows[0] if rows else []
        required_headers = ("Artist", "Title", self.track_url_header)
        if any(header.count(name) != 1 for name in required_headers) or any(
            header.count(name) > 1 for name in OPTIONAL_HEADERS
        ):
            raise TrackOverridesError(f"{TAB} has unexpected headers")
        columns = {name: header.index(name) for name in required_headers}
        columns.update({name: header.index(name) for name in OPTIONAL_HEADERS if name in header})
        date_column = columns.get(LAST_ACCESSED_HEADER)
        pairs, mapping = set(), {}
        accessed_rows = {}
        for index, row in enumerate(rows[1:], 2):
            artist, title, url = (
                row[columns[name]] if columns[name] < len(row) else "" for name in required_headers
            )
            if not artist.strip() or not title.strip():
                continue
            key = (artist, title)
            pairs.add(key)
            if key not in accessed_rows or (url.strip() and key not in mapping):
                accessed = row[date_column] if date_column is not None and date_column < len(row) else ""
                accessed_rows[key] = (index - 1, accessed)
            if url.strip():
                track = self.parse_track_url(url.strip())
                if not track:
                    raise TrackOverridesError(f"Invalid {self.provider} track URL in {TAB} row {index}")
                if mapping.setdefault(key, track) != track:
                    raise TrackOverridesError(f"Conflicting {self.provider} track URLs in {TAB} row {index}")
        self.columns = columns
        self.mapping = mapping
        self.pairs = pairs
        self.accessed_rows = accessed_rows
        self.sheet_id = sheet["properties"]["sheetId"]
        return self.mapping

    def resolve_miss(self, artist, title):
        """Return the exact pair's override or queue an unknown pair for review."""
        self.load()
        key = (artist, title)
        if not artist.strip() or not title.strip():
            return None
        today = datetime.now(timezone.utc).date().isoformat()
        if key in self.pairs:
            self._touch(key, today)
        if key in self.pairs:
            return self.mapping.get(key)
        value = json.dumps(key, ensure_ascii=False)
        digest = hashlib.sha256(value.encode()).digest()
        base_id = int.from_bytes(digest[:4], "big")
        row = {"sheetId": self.sheet_id, "dimension": "ROWS", "startIndex": 1, "endIndex": 2}
        for offset in range(5):
            cells = {"Artist": artist, "Title": title}
            if LAST_ACCESSED_HEADER in self.columns:
                cells[LAST_ACCESSED_HEADER] = today
            status_format = []
            if STATUS_HEADER in self.columns:
                cells[STATUS_HEADER] = "⌛️"
                column = self.columns[STATUS_HEADER]
                status_format = [{"repeatCell": {
                    "range": {
                        "sheetId": self.sheet_id, "startRowIndex": 1, "endRowIndex": 2,
                        "startColumnIndex": column, "endColumnIndex": column + 1,
                    },
                    "cell": {"userEnteredFormat": {
                        "horizontalAlignment": "CENTER",
                    }},
                    "fields": "userEnteredFormat.horizontalAlignment",
                }}]
            metadata_id = (base_id + offset) % (2**31 - 1) + 1
            # The row and its unique key are created atomically. Deleting the row
            # in Sheets also removes its metadata so the pair can be logged again.
            metadata = {
                "metadataId": metadata_id, "metadataKey": self.metadata_key,
                "metadataValue": value, "visibility": "DOCUMENT",
                "location": {"dimensionRange": row},
            }
            response = self.session.post(f"{self.url}:batchUpdate", json={"requests": [
                {"insertDimension": {"range": row, "inheritFromBefore": False}},
                *({"updateCells": {
                    "start": {"sheetId": self.sheet_id, "rowIndex": 1, "columnIndex": self.columns[name]},
                    "rows": [{"values": [{"userEnteredValue": {"stringValue": text}}]}],
                    "fields": "userEnteredValue",
                }} for name, text in cells.items()),
                *status_format,
                {"createDeveloperMetadata": {"developerMetadata": metadata}},
            ]}, timeout=30)
            if response.ok:
                break
            if response.status_code not in (400, 409):
                raise self._write_error(response)
            existing = self.session.get(f"{self.url}/developerMetadata/{metadata_id}", timeout=30)
            if not existing.ok:
                raise self._write_error(response)
            # The failed batch may have raced another writer, or the old
            # metadata may remain on a row whose cells were edited or cleared.
            self.load(refresh=True)
            if key in self.pairs:
                self._touch(key, today)
                return self.mapping.get(key)
        else:
            raise TrackOverridesError(f"Could not allocate a unique review row in {TAB}")
        self.pairs.add(key)
        self.accessed_rows[key] = (1, today)

    def _touch(self, key, today):
        if LAST_ACCESSED_HEADER not in self.columns or self.accessed_rows[key][1] == today:
            return
        # Other writes can insert rows above this pair, so locate it again before updating.
        self.load(refresh=True)
        if LAST_ACCESSED_HEADER not in self.columns or key not in self.pairs:
            return
        row, accessed = self.accessed_rows[key]
        if accessed == today:
            return
        response = self.session.post(f"{self.url}:batchUpdate", json={"requests": [
            {"updateCells": {
                "start": {"sheetId": self.sheet_id, "rowIndex": row,
                          "columnIndex": self.columns[LAST_ACCESSED_HEADER]},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": today}}]}],
                "fields": "userEnteredValue",
            }},
        ]}, timeout=30)
        if not response.ok:
            raise TrackOverridesError(f"Updating {LAST_ACCESSED_HEADER} returned HTTP {response.status_code}")
        self.accessed_rows[key] = (row, today)

    @staticmethod
    def _write_error(response):
        return TrackOverridesError(f"Recording a miss in {TAB} returned HTTP {response.status_code}")
