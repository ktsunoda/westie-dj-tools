"""Run the tagged DJ Set Processor workflows against a configured Drive folder and workbook."""

import logging
import os

from contextlib import ExitStack

from requests import Session
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials

from google_outputs import DriveFolder, HistorySheet
from shared.spotify import TrackOverrides
from shared.tidal import TidalTrackOverrides
from spotify_output import SETTINGS as SPOTIFY_SETTINGS, SpotifyPlaylist
from tidal_output import SETTINGS as TIDAL_SETTINGS, TidalPlaylist
from workflow import run_workflows


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        scopes = ["https://www.googleapis.com/auth/drive",
                  "https://www.googleapis.com/auth/spreadsheets"]
        credentials = Credentials.from_service_account_file(
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"], scopes=scopes
        )
        with ExitStack() as stack:
            session = stack.enter_context(AuthorizedSession(credentials, refresh_timeout=15))
            drive = DriveFolder(session, os.environ["DJ_SET_DRIVE_FOLDER_ID"])
            history = HistorySheet(session, os.environ["DJ_SET_SPREADSHEET_ID"])
            outputs = {"DH": history}
            auth_checks = {}
            if any(os.environ.get(name) for name in SPOTIFY_SETTINGS):
                overrides = TrackOverrides.from_env(session)
                outputs["SP"] = SpotifyPlaylist(stack.enter_context(Session()), overrides)
                auth_checks["SP"] = outputs["SP"].access_token
            if any(os.environ.get(name) for name in TIDAL_SETTINGS):
                overrides = TidalTrackOverrides.from_env(session)
                outputs["TP"] = TidalPlaylist(stack.enter_context(Session()), overrides)
                auth_checks["TP"] = outputs["TP"].access_token
            return run_workflows(
                list(drive.files()), drive.download, drive.rename, outputs,
                auth_checks=auth_checks,
                save_status=drive.save_status,
            )
    except Exception as error:
        logging.error("Job setup or Drive listing failed (%s)", type(error).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
