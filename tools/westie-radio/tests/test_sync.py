import errno
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from shared.virtualdj import parse_m3u
from westie_radio import Drive, HttpError, Spotify, SyncError, request, sync


PLAY = "#EXTVDJ:<artist>SOFI TUKKER & Silva</artist><title>Café (Radio Edit)</title><remix>Live</remix><songlength>201.732</songlength>\r\n/music/Café.m4a\r\n"


class RequestTests(TestCase):
    @patch("westie_radio.monotonic", side_effect=[10, 40.25])
    def test_transport_failures_report_type_and_time_without_request_details(self, clock):
        session = Mock()
        session.request.side_effect = TimeoutError("private token or URL")
        with self.assertRaisesRegex(
            SyncError, r"Spotify token POST request failed after 30\.25s \(TimeoutError\)"
        ) as failure:
            request(session, "Spotify token", "POST", "https://example.invalid")
        self.assertNotIn("private token or URL", str(failure.exception))
        self.assertTrue(failure.exception.__suppress_context__)


    def test_transport_failure_reports_nested_types_and_errno_without_messages(self):
        class TransportError(Exception):
            pass

        network_error = OSError(errno.ECONNRESET, "private hostname")
        wrapped = TransportError("private URL")
        wrapped.reason = network_error
        session = Mock()
        session.request.side_effect = ConnectionError(wrapped, "private response")
        with self.assertRaisesRegex(
            SyncError, rf"ConnectionError -> TransportError -> ConnectionResetError\[errno={errno.ECONNRESET}\]"
        ) as failure:
            request(session, "Spotify token", "POST", "https://example.invalid")
        self.assertNotIn("private", str(failure.exception))

    def test_rate_limit_reports_safe_retry_after_for_spotify_and_tidal(self):
        for service in ("Spotify", "TIDAL"):
            for headers, delay in (
                ({"Retry-After": "30"}, "30s"),
                ({}, "unknown"),
                ({"Retry-After": "unexpected value"}, "unknown"),
            ):
                with self.subTest(service=service, headers=headers):
                    session = Mock()
                    session.request.return_value = Mock(status_code=429, headers=headers)
                    with patch("shared.http_retry.sleep"), self.assertRaisesRegex(
                        HttpError, f"HTTP 429.*Retry-After={delay}"
                    ) as error:
                        request(session, service, "GET", "https://example.invalid")
                    self.assertEqual(error.exception.status, 429)


    @patch("shared.http_retry.sleep")
    def test_tidal_get_retries_after_server_delay(self, sleep):
        session = Mock()
        success = Mock(status_code=200)
        session.request.side_effect = [Mock(status_code=429, headers={"Retry-After": "4"}), success]
        self.assertIs(request(session, "TIDAL", "GET", "https://example.invalid",
                              operation="playlist items read"), success)
        sleep.assert_called_once_with(4)

    @patch("shared.http_retry.sleep")
    def test_tidal_does_not_retry_writes_or_wait_past_budget(self, sleep):
        for method, delay in (("POST", "4"), ("GET", "31")):
            with self.subTest(method=method):
                session = Mock()
                session.request.return_value = Mock(status_code=429, headers={"Retry-After": delay})
                with self.assertRaises(HttpError):
                    request(session, "TIDAL", method, "https://example.invalid")
                self.assertEqual(session.request.call_count, 1)
        sleep.assert_not_called()

    @patch("shared.http_retry.sleep")
    def test_drive_http_errors_identify_the_operation(self, sleep):
        session = Mock()
        session.request.return_value = Mock(status_code=500, headers={})
        drive = Drive(session, session, "history-folder", "checkpoint-file")
        for operation, label in (
            (drive.histories, "history listing GET"),
            (lambda: drive.download({"id": "history-file"}), "history download GET"),
            (drive.load, "checkpoint read GET"),
            (lambda: drive.save({}), "checkpoint write PATCH"),
        ):
            with self.subTest(label=label):
                with self.assertRaisesRegex(HttpError, f"Drive {label} returned HTTP 500"):
                    operation()


    @patch("shared.http_retry.sleep")
    def test_spotify_and_drive_reads_recover_in_the_same_run(self, sleep):
        for service, status, headers, delay in (
            ("Spotify", 429, {"Retry-After": "4"}, 4),
            ("Drive checkpoint read", 500, {}, 2),
        ):
            with self.subTest(service=service), self.assertLogs("westie_radio") as logs:
                session = Mock()
                success = Mock(status_code=200)
                session.request.side_effect = [Mock(status_code=status, headers=headers), success]
                self.assertIs(request(session, service, "GET", "https://example.invalid"), success)
                sleep.assert_called_with(delay)
                self.assertIn("recovered", logs.output[-1])

    @patch("westie_radio.sleep")
    def test_spotify_playlist_read_restarts_at_zero_after_snapshot_change(self, sleep):
        spotify = Spotify(Mock(), "playlist")
        spotify.snapshot = Mock(side_effect=["old", "new", "new", "new"])
        spotify.api = Mock(side_effect=[
            {"items": [{"item": {"uri": "stale"}}], "next": None, "total": 1},
            {"items": [{"item": {"uri": "current"}}], "next": None, "total": 1},
        ])
        self.assertEqual(spotify.items(), ("new", ["current"]))
        self.assertEqual([call.kwargs["params"]["offset"] for call in spotify.api.call_args_list], [0, 0])
        sleep.assert_called_once_with(1)


class History:
    def __init__(self):
        self.state = {}
        self.text = PLAY
        self.files = [{"id": "older", "modifiedTime": "2026-10-02T00:00:00Z"},
                      {"id": "late", "modifiedTime": "2026-10-02T01:00:00Z"}]

    def load(self):
        return deepcopy(self.state)

    def save(self, state):
        self.state = deepcopy(state)

    def histories(self):
        return self.files

    def download(self, item):
        return self.text


class Playlist:
    playlist = "test"

    def __init__(self):
        self.uris = []
        self.writes = []

    def items(self):
        return str(len(self.writes)), self.uris.copy()

    def search(self, artist, title, remix):
        return "repeat"

    def append(self, uris):
        self.writes.append("append")
        self.uris.extend(uris)

    def remove(self, snapshot, uris):
        self.writes.append("remove")
        self.uris = [uri for uri in self.uris if uri not in uris]
        return str(len(self.writes))


class SyncTests(TestCase):
    def setUp(self):
        self.drive = History()
        self.spotify = Playlist()

    def test_parser_reuses_order_and_metadata(self):
        plays = parse_m3u("\ufeff#EXTM3U\r\n" + PLAY * 2)
        self.assertEqual([play["position"] for play in plays], [1, 2])
        self.assertEqual(plays[0]["remix"], "Live")
        self.assertEqual(plays[1]["duration_seconds"], 201.732)

    def test_drive_private_download(self):
        reader = Mock()
        reader.request.return_value.status_code = 200
        reader.request.return_value.content = ("\ufeff" + PLAY).encode()
        drive = Drive(reader, Mock(), "history", "checkpoint")
        self.assertEqual(drive.download({"id": "file", "resourceKey": "key"}), PLAY)
        self.assertEqual(reader.request.call_args.kwargs["headers"], {
            "X-Goog-Drive-Resource-Keys": "file/key",
        })

    def test_late_history_repeats_and_unchanged_rerun(self):
        sync(self.drive, self.spotify)
        sync(self.drive, self.spotify)
        self.drive.text += PLAY
        sync(self.drive, self.spotify)
        self.assertEqual(self.spotify.writes, ["append", "append"])
        self.assertEqual(self.spotify.uris, ["repeat", "repeat"])
        self.assertEqual(self.drive.state["positions"], {"late": 2})

    def test_search_failure_advances(self):
        self.spotify.search = Mock(side_effect=SyncError("search failed"))
        sync(self.drive, self.spotify)
        sync(self.drive, self.spotify)
        self.spotify.search.assert_called_once_with("SOFI TUKKER & Silva", "Café (Radio Edit)", "Live")
        self.assertEqual(self.drive.state["positions"], {"late": 1})
        self.assertEqual(self.spotify.writes, [])

    def test_interrupted_append_is_reconciled(self):
        append = self.spotify.append

        def interrupted(uris):
            append(uris)
            raise SyncError("response lost")

        self.spotify.append = interrupted
        with self.assertRaises(SyncError):
            sync(self.drive, self.spotify)
        sync(self.drive, self.spotify)
        self.assertEqual(self.spotify.uris, ["repeat"])
        self.assertEqual(self.drive.state["positions"], {"late": 1})

    def test_definite_rejection_leaves_position_retryable(self):
        append = self.spotify.append
        self.spotify.append = Mock(side_effect=HttpError("Spotify", "POST", 429))
        with self.assertRaises(HttpError):
            sync(self.drive, self.spotify)
        self.assertEqual(self.drive.state["positions"], {})
        self.assertNotIn("pending", self.drive.state)
        self.spotify.append = append
        sync(self.drive, self.spotify)
        self.assertEqual(self.spotify.uris, ["repeat"])

    def test_trim_by_uri_can_remove_newer_copies(self):
        self.spotify.uris = ["repeat"] + [str(n) for n in range(199)]
        sync(self.drive, self.spotify)
        self.assertEqual(self.spotify.writes, ["append", "remove"])
        self.assertEqual(self.spotify.uris, [str(n) for n in range(199)])

    def test_interrupted_trim_is_reconciled(self):
        self.drive.text = ""
        self.spotify.uris = [str(n) for n in range(201)]
        remove = self.spotify.remove

        def interrupted(snapshot, uris):
            remove(snapshot, uris)
            raise SyncError("response lost")

        self.spotify.remove = interrupted
        with self.assertRaises(SyncError):
            sync(self.drive, self.spotify)
        sync(self.drive, self.spotify)
        self.assertEqual(self.spotify.writes, ["remove"])
        self.assertEqual(self.spotify.uris, [str(n) for n in range(1, 201)])

    def test_pending_spotify_trim_accepts_extra_copy_under_limit_without_history(self):
        self.drive.files = []
        self.spotify.uris = [str(n) for n in range(199)]
        self.drive.state = {
            "playlist": "test", "positions": {"late": 12},
            "pending": {"kind": "trim", "after": self.spotify.uris[:196] + self.spotify.uris[197:]},
        }
        with self.assertLogs("westie_radio", level="WARNING") as logs:
            sync(self.drive, self.spotify)
        self.assertIn("expected 198, observed 199", logs.output[0])
        self.assertEqual(self.drive.state, {"playlist": "test", "positions": {"late": 12}})
        self.assertEqual(self.spotify.writes, [])

    def test_pending_spotify_trim_still_checks_overflow(self):
        self.drive.state = {
            "playlist": "test", "positions": {},
            "pending": {"kind": "trim", "after": []},
        }
        self.spotify.uris = [str(n) for n in range(201)]
        with self.assertRaisesRegex(SyncError, "needs review"):
            sync(self.drive, self.spotify)
        self.assertIn("pending", self.drive.state)
        self.assertEqual(self.spotify.writes, [])

    def test_trim_accepts_extra_removals_immediately(self):
        self.spotify.uris = [str(n) for n in range(200)]
        def remove_extra(snapshot, uris):
            self.spotify.writes.append("remove")
            del self.spotify.uris[:2]
            return "new"
        self.spotify.remove = remove_extra
        sync(self.drive, self.spotify)
        self.assertEqual(len(self.spotify.uris), 199)
        self.assertNotIn("pending", self.drive.state)
        self.assertEqual(self.drive.state["positions"], {"late": 1})

    def test_ambiguous_append_pauses_before_another_write(self):
        self.spotify.append = Mock(side_effect=SyncError("response lost"))
        with self.assertRaises(SyncError):
            sync(self.drive, self.spotify)
        with self.assertRaisesRegex(SyncError, "needs review"):
            sync(self.drive, self.spotify)
        self.spotify.append.assert_called_once()

    def test_missing_history_does_not_write(self):
        self.drive.files = []
        sync(self.drive, self.spotify)
        self.assertEqual(self.spotify.writes, [])

    def test_file_switch_keeps_old_positions(self):
        older, late = self.drive.files
        sync(self.drive, self.spotify)
        self.drive.files = [older]
        sync(self.drive, self.spotify)
        self.drive.files = [older, late]
        sync(self.drive, self.spotify)
        self.assertEqual(self.drive.state["positions"], {"late": 1, "older": 1})
        self.assertEqual(self.spotify.writes, ["append", "append"])

    def test_expired_spotify_authorization_reports_reconnect(self):
        session = Mock()
        response = session.request.return_value
        response.status_code = 400
        response.json.return_value = {
            "error": "invalid_grant", "error_description": "private diagnostic",
        }
        with self.assertRaisesRegex(SyncError, "Reconnect Westie Radio") as failure:
            request(session, "Spotify token", "POST", "https://example.test/token")
        self.assertNotIn("private diagnostic", str(failure.exception))
        session.request.assert_called_once()

    def test_successful_trim_can_leave_a_newer_copy(self):
        self.spotify.uris = ["repeat"] + [str(n) for n in range(199)]

        def keep_newer_copy(snapshot, uris):
            self.assertEqual(uris, ["repeat"])
            self.spotify.writes.append("remove")
            self.spotify.uris.pop(0)
            return str(len(self.spotify.writes))

        self.spotify.remove = keep_newer_copy
        sync(self.drive, self.spotify)
        self.assertEqual(self.spotify.uris, [str(n) for n in range(199)] + ["repeat"])
        self.assertNotIn("pending", self.drive.state)



class SpotifyIntegrationTests(TestCase):
    @patch("westie_radio.find_track", return_value="spotify:track:match")
    def test_search_passes_play_metadata_to_shared_matcher(self, find_track):
        spotify = Spotify(Mock(), "playlist")
        artist, title, remix = "Artist", "Song", "Radio Edit"

        self.assertEqual(spotify.search(artist, title, remix), "spotify:track:match")
        find_track.assert_called_once_with(spotify.api, artist, title, remix)
