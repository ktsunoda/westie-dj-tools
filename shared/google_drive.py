"""Read Google Drive files using the caller's authenticated GET function."""

DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"


def iter_folder_files(get, folder_id, fields, *, page_size=None):
    params = {
        "q": f"'{folder_id}' in parents and trashed = false",
        "fields": f"nextPageToken,files({fields})",
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    }
    if page_size is not None:
        params["pageSize"] = page_size
    while True:
        page = get(DRIVE_FILES_URL, params=params, timeout=30).json()
        yield from page["files"]
        next_page = page.get("nextPageToken")
        if not next_page:
            return
        params = {**params, "pageToken": next_page}


def download_text(get, file_id, *, resource_key=None):
    headers = {"X-Goog-Drive-Resource-Keys": f"{file_id}/{resource_key}"} if resource_key else {}
    response = get(
        f"{DRIVE_FILES_URL}/{file_id}",
        params={"alt": "media", "supportsAllDrives": "true"},
        headers=headers,
        timeout=30,
    )
    return response.content.decode("utf-8-sig")
