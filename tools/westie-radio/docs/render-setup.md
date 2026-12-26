# Westie Radio on Render

Use a Render Cron Job named `westie-radio`. Create one for a fresh deployment or reuse an existing cron job. If you are migrating from Apps Script, keep the old trigger active while testing against separate resources.

## Test configuration

1. In Google Cloud, enable the Google Drive API, create a dedicated Westie Radio service account, and obtain its JSON key. Store the key as a Render secret file.
2. In Google Drive, create a test history folder containing a sample `YYYY-MM-DD.m3u` file. Upload a plain JSON file named `checkpoint-test.json` with contents `{}` outside the history folder. Create the file under your Google account so it has a human owner. Share the history folder with the service account as Viewer and the checkpoint as Editor. Use the folder ID for history and the file ID for the checkpoint.
3. Create a separate test playlist in Spotify that the authorizing account can edit, and create or select your Spotify developer app. Authorize the app using the instructions below.
4. In Render, connect your cron job to this repository and enter the settings below. For the first deploy, use the test playlist, history folder, and checkpoint IDs.

| Render setting | Value |
| --- | --- |
| Root directory | Leave blank to use the repository root |
| Runtime | Python 3.10 or newer |
| Build command | `pip install -r tools/westie-radio/requirements.txt` |
| Cron command | `cd tools/westie-radio && PYTHONPATH=../.. python -m westie_radio` |
| Schedule | `*/15 * * * *` |
| Secret file | `westie-radio-service-account.json` |
| `GOOGLE_APPLICATION_CREDENTIALS` | `/etc/secrets/westie-radio-service-account.json` |
| `VDJ_HISTORY_GOOGLE_DRIVE_FOLDER_ID` | Test history folder ID |
| `DRIVE_CHECKPOINT_FILE_ID` | Test JSON file ID |
| `SPOTIFY_PLAYLIST_ID` | Test playlist ID |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | Spotify app credentials |
| `SPOTIFY_REFRESH_TOKEN` | Authorizing user's refresh token |

Obtain the Spotify refresh token using Spotify's [Authorization Code flow](https://developer.spotify.com/documentation/web-api/tutorials/code-flow) and a redirect URI registered with the Spotify app. Request the applicable playlist write scopes (`playlist-modify-private` or `playlist-modify-public`) and `playlist-read-private` for private playlist reads. Enter private settings directly into Render or supply them as local environment variables for testing. Keep keys, tokens, and private IDs out of Git and logs.

## Verify the test job

- Run `cd tools/westie-radio && PYTHONPATH=../.. python -m westie_radio check-drive` with the test configuration to check listing, downloading a matching file if present, and saving and reading back the checkpoint. This command does not contact Spotify. Run it while the sync job is idle because it rewrites the checkpoint with its current contents.
- Run the sync twice with unchanged history. Verify that the second run adds and removes zero entries. Append a repeated play, run again, and confirm that it is added once.
- Exercise overflow past 200 and confirm that trimming removes the URIs selected from the oldest entries. All copies of those URIs can be removed, including more recent copies.
- Verify the checkpoint survives a redeploy. If a write is interrupted, the next run checks the observed playlist against the expected result. Spotify accepts a verified playlist at or below 200 entries after a trim, logging any discrepancy. An inconclusive append or TIDAL write leaves the pending operation in Drive and stops the run. Review the actual playlist and saved pending operation before resuming.
- Use Render's Logs and Runs pages for sync summaries and errors.

## Spotify authorization alerts

Set the cron job's notifications to **Only failure notifications** and enable **Email** as a notification destination in the Render workspace. Render sends failure emails for failed runs, including when Spotify rejects the refresh token. The job logs a reconnect message for `invalid_grant` and exits before reading or updating the checkpoint or playlist.

Spotify refresh tokens expire six months after authorization. Reauthorize the Spotify app and replace `SPOTIFY_REFRESH_TOKEN` in Render to resume from the saved position. Trigger one run to verify the replacement. [Render notifications](https://render.com/docs/notifications) · [Spotify refresh token expiration](https://developer.spotify.com/blog/2026-06-18-refresh-token-expiration)

## Start production

After the test passes, stop the old sync trigger if you have one and wait for any in-flight run. Upload a fresh production checkpoint file containing `{}`. With the production Drive folder, checkpoint file, and Spotify playlist IDs configured, run `cd tools/westie-radio && PYTHONPATH=../.. python -m westie_radio seed` while the scheduled job is idle. It records the current end of every matching file and does not call Spotify. Then activate the schedule and verify both the first run and an unchanged rerun. If you want a clean deployment to import the current history file on its first run, leave the fresh checkpoint as `{}` and skip seeding.

## Move an existing Render sync

Point the existing cron job to this repository and apply the root directory, build command, and cron command together as shown above. The shared matcher must be available from the repository root. Keep its schedule, credentials, playlist ID, history folder ID, and checkpoint file ID. Deploy the new source and verify the next scheduled run.

## TIDAL destination

Use a separate cron and a fresh Drive checkpoint owned by your Google account.
Use the same build and cron commands, history folder and Drive access as the
Spotify job. Set these variables in the TIDAL cron's private settings.

| Variable | Value |
| --- | --- |
| `WESTIE_RADIO_PROVIDER` | `tidal` |
| `DRIVE_CHECKPOINT_FILE_ID` | The TIDAL-only checkpoint JSON file ID |
| `TIDAL_CLIENT_ID` | Registered TIDAL developer app ID |
| `TIDAL_PLAYLIST_ID` | Editable TIDAL destination playlist ID |
| `TIDAL_COUNTRY_CODE` | Two-letter catalog country code, such as `US` |
| `TIDAL_REFRESH_TOKEN` | TIDAL user refresh token, stored as a Render secret |
| `TIDAL_SEARCH_SPREADSHEET_ID` | Optional ID of a separate TIDAL overrides workbook |

Authorize the TIDAL app with `search.read playlists.read playlists.write` and
save the refresh token directly in Render. The cron's service account needs
Viewer access to history and Editor access to its checkpoint. Keep tokens
out of Git, terminal output, and logs. The verified refresh flow reuses the
existing refresh token. If TIDAL returns a different refresh token, the cron
stops before processing plays and reports that reauthorization is required.

TIDAL uses the shared catalog matcher with TIDAL queries and recording
metadata. It tries at most four distinct catalog queries per play. The
track version, credits, availability, and release metadata inform matching.
VirtualDJ duration, when present, helps rank credible candidates. Any
catalog miss can use the separate TIDAL overrides workbook.

Seed a fresh checkpoint at cutover to start with new plays. Use a test
playlist and checkpoint to validate matching and repeated runs first.


For TIDAL overrides, create a separate workbook with a **Track Overrides** tab
and columns named `Artist`, `Title`, and `Tidal Track URL`. The optional
`Status` and `Last Accessed` columns work as in the Spotify workbook. Enable
the Sheets API and give the TIDAL cron's service account Editor access. A
catalog miss looks up the exact original artist and title. An unknown pair
is queued once for review. Existing checkpoints do not replay old misses.
