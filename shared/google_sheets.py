"""Shared Google Sheets batch value requests."""

SPREADSHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets"


def batch_get_values(get, ranges, *, render_option):
    data = get(
        "/values:batchGet",
        params={"ranges": ranges, "valueRenderOption": render_option},
    )
    return [item.get("values", []) for item in data["valueRanges"]]


def batch_update_raw_values(post, spreadsheet_url, updates, *, timeout):
    return post(
        f"{spreadsheet_url}/values:batchUpdate",
        json={"valueInputOption": "RAW", "data": updates},
        timeout=timeout,
    )
