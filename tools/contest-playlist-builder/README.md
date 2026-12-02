# Contest Playlist Builder

This daily Python job ports Westie Contest Music Tools from Google Apps Script. It reads year tabs from 2012 onward, in ascending order, locates the Competition column by its header on each tab, and rebuilds the six division lists in the existing output workbook. Spotify searches process rows after each division's saved physical sheet row in `Spotify Sync State`. A search with no result is logged to `Failed Searches`, whose timestamp is stored as UTC ISO 8601 text. An API error stops the run. Division checkpoints are saved after that division's work finishes. The job
records a pending write in column C of `Spotify Sync State` before
appending; it refuses to reuse an occupied column and does not overwrite
existing A:B data.

The port keeps the original case-insensitive division substring matching, case-sensitive artist/title deduplication. Playlist targets are configured per environment. The shared Spotify matcher checks title, artist credits, and recording version. Use `PYTHONPATH=. python tools/contest-playlist-builder/sync.py --summary` for the separate `Summary` helper.

## Playlist targets

Set `SPOTIFY_PLAYLIST_IDS` to a JSON object containing the six division names and their distinct, bare Spotify playlist IDs. Use test playlist IDs for local write tests and production IDs in Render. Copy this shape and replace every placeholder.

```json
{
  "Newcomer": "<newcomer-playlist-id>",
  "Novice": "<novice-playlist-id>",
  "Intermediate": "<intermediate-playlist-id>",
  "Advanced": "<advanced-playlist-id>",
  "All Star": "<all-star-playlist-id>",
  "Champions": "<champions-playlist-id>"
}
```

`--check` and `--summary` do not require playlist targets.

## Check before retrying a failed run

With the sync job idle and the workbooks and playlists unchanged, use the same
configuration as the failed run:

```sh
PYTHONPATH=. python tools/contest-playlist-builder/sync.py --retry-check
```

The check uses read-only Sheets access and Spotify reads (plus token refresh).
It requires access to read the destination playlists with the Spotify account
already configured for the job. Private playlists may require reauthorizing
with `playlist-read-private` in addition to the existing modify scopes. The
existing `--check` still works without Spotify credentials.

For each division, the check validates the saved Sheets prefix, rebuilds
what a retry would attempt, resolves tracks using the same matcher and
existing overrides, and reports how many pending, resolved tracks in order
match the current Spotify tail. A partial match can occur if only some
append batches landed. It never queues new misses, writes counters, adds or
removes tracks, or runs the retry. A match is evidence to review, not proof
that this run appended those tracks. No match is not a green light: later
playlist edits, changed search results or overrides, and unreadable tracks
can hide earlier writes. Check the failed run’s logs and destination before
retrying or changing state.

An interrupted write now blocks normal sync before it can replay. Keep the
job idle and preserve the original configuration and input. Look at the
blocked division's `Pending Playlist Write` cell in column C, the failed run
logs, and the destination. The cell records the playlist, intended ending
sheet row, track count, and a fingerprint of the original ordered tracks.
If you independently confirm all planned output landed, set the
division's counter in column B to the recorded ending row and clear only
that division's column C cell in the same edit. If you confirm nothing
landed, or have reconciled any partial output so a retry cannot duplicate
it, clear that division's column C cell without moving the counter. If
you cannot determine what landed, leave the marker in place. Do not clear
the column header. This assumes one active sync writer.

## Cutover

1. Set up a Google service account with the Sheets API enabled. Give it Viewer access to the DJ history workbook and Editor access to the existing output workbook. Set `SOURCE_SHEET_ID` to the DJ history workbook ID, set `OUTPUT_SHEET_ID` to the existing output workbook ID and point `GOOGLE_APPLICATION_CREDENTIALS` at the service account JSON.
2. From the repository root, install `tools/contest-playlist-builder/requirements.txt` and run `PYTHONPATH=. python tools/contest-playlist-builder/sync.py --check`. This compares the rebuilt prefix through each saved row with the existing division tab and reports the pending counts. It makes no writes and requires no Spotify credentials. Resolve any reported discrepancy before cutover and keep all six saved counters.
3. Obtain a fresh Spotify refresh token for the app using the account permitted to update the six existing playlists. The authorization scopes are `playlist-modify-public playlist-modify-private`. Set `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, and `SPOTIFY_REFRESH_TOKEN` in Render. Keep credentials out of Git.
4. Disable the existing Apps Script refresh and Spotify sync triggers before enabling the Render job so only one job writes to the division tabs and counters. Connect the repo using `render.yaml` and upload the Google JSON as the Render secret file `google-drive.json`. The Blueprint runs daily at noon UTC.
5. Verify the first Render run in its logs and compare the saved rows and playlist additions against the preflight counts. Review a failure after a playlist append before triggering another run.

## Legacy behavior observed in Code.gs

- Division and Summary refreshes overwrite the new result range in place. If a rebuilt list shrinks, cells beyond the new range remain. The port keeps those cells and checks the saved prefix before writing.
- Spotify still writes in batches of up to 100 and advances the counter after the entire division, but a pending write now stops the next run when the previous outcome is uncertain. Already-interrupted runs from before this change have no marker; use the read-only comparison and inspect outputs before the first retry.
- The November 24, 2026 failure occurred when Apps Script attempted to obtain a Spotify token. The port reports token-refresh and API authorization failures with the operation and HTTP status. It uses Spotify's current playlist items endpoint.

Run the offline checks with `python -m unittest discover -s tools/contest-playlist-builder -v`.
