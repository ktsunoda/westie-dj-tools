from unittest import TestCase
from unittest.mock import Mock, patch

from test_sync import History, Playlist
from tidal import Tidal, TidalTrackOverrides
from westie_radio import HttpError, SyncError, sync


class TidalPlaylist(Playlist):
    def __init__(self):
        super().__init__()
        self.occurrences = []

    def items(self):
        return self.occurrences.copy(), self.uris.copy()

    def append(self, ids):
        start = len(self.occurrences)
        self.occurrences.extend(f"entry-{i}" for i in range(start, start + len(ids)))
        super().append(ids)

    def remove(self, occurrences, ids):
        assert self.occurrences[:len(ids)] == occurrences
        assert self.uris[:len(ids)] == ids
        del self.occurrences[:len(ids)]
        del self.uris[:len(ids)]


class TidalTests(TestCase):
    def test_catalog_search_keeps_requested_version(self):
        request = Mock()
        artist = {"id": "artist", "type": "artists", "attributes": {"name": "Artist"}}
        tracks = [
            {
                "type": "tracks", "id": key,
                "attributes": {"title": title, "availability": ["STREAM"]},
                "relationships": {"artists": {"data": [{"id": "artist"}]}},
            }
            for key, title in (("studio", "Song"), ("live", "Song - Live"))
        ]
        request.return_value.json.return_value = {
            "data": [{"relationships": {"tracks": {"data": [{"id": x["id"]} for x in tracks]}}}],
            "included": [artist, *tracks],
        }
        tidal = Tidal(request, "playlist", "US")
        self.assertEqual(tidal.search("Artist", "Song", "Live"), "live")
        self.assertEqual(request.call_args.kwargs["params"]["filter[query]"], "Artist Song - Live")
        tracks[1]["attributes"].update(title="Song", version="Live")
        self.assertEqual(tidal.search("Artist", "Song", "Live"), "live")
        self.assertEqual(tidal.search("Artist", "Song", ""), "studio")
        self.assertEqual(tidal.search("Artist", "Song", "Acoustic"), None)

    def test_same_title_versions_use_release_metadata_and_verified_original(self):
        request = Mock()
        artist = {"id": "artist", "type": "artists",
                  "attributes": {"name": "Earth, Wind & Fire"}}
        releases = [
            ("original", "USSM17800845", "The Best Of Earth, Wind & Fire Vol. 1"),
            ("single", "USSM11507794", "September"),
            ("live", "live-isrc", "Live In Japan"),
        ]
        included = [artist]
        for track_id, isrc, album in releases:
            included.extend([
                {"type": "albums", "id": track_id, "attributes": {"title": album}},
                {"type": "tracks", "id": track_id,
                 "attributes": {"title": "September", "availability": ["STREAM"], "isrc": isrc},
                 "relationships": {"artists": {"data": [{"id": "artist"}]},
                                   "albums": {"data": [{"id": track_id}]}}},
            ])
        links = [{"id": key} for key in ("live", "single", "original")]
        request.return_value.json.return_value = {
            "data": [{"relationships": {"tracks": {"data": links}}}],
            "included": included,
        }
        tidal = Tidal(request, "playlist", "US")
        self.assertEqual(tidal.search("Earth, Wind & Fire", "September", ""), "original")
        links.pop()
        self.assertEqual(tidal.search("Earth, Wind & Fire", "September", ""), "single")
        links.pop()
        self.assertIsNone(tidal.search("Earth, Wind & Fire", "September", ""))

    def test_equal_candidates_follow_tidal_relevance_order(self):
        request = Mock()
        tracks = [
            {"id": track_id, "type": "tracks",
             "attributes": {"title": "Song", "availability": ["STREAM"]},
             "relationships": {"artists": {"data": [{"id": "artist"}]}}}
            for track_id in ("first", "second")
        ]
        request.return_value.json.return_value = {
            "data": [{"relationships": {"tracks": {"data": [{"id": "second"}, {"id": "first"}]}}}],
            "included": [
                {"id": "artist", "type": "artists", "attributes": {"name": "Artist"}},
                *tracks,
            ],
        }
        self.assertEqual(Tidal(request, "playlist", "US").search("Artist", "Song", ""), "second")

    def test_tidal_override_reads_separate_workbook_after_catalog_miss(self):
        session = Mock()
        session.get.return_value.json.return_value = {"sheets": [{
            "properties": {"title": "Track Overrides", "sheetId": 0},
            "data": [{"rowData": [
                {"values": [{"formattedValue": value} for value in row]}
                for row in (
                    ("Artist", "Title", "Tidal Track URL"),
                    ("SOFI TUKKER & Silva", "Café (Radio Edit)", "https://tidal.com/browse/track/123"),
                )
            ]}],
        }]}
        with patch.dict("os.environ", {
            "SPOTIFY_SEARCH_SPREADSHEET_ID": "spotify-book",
            "TIDAL_SEARCH_SPREADSHEET_ID": "tidal-book",
        }):
            overrides = TidalTrackOverrides.from_env(session)
        playlist = TidalPlaylist()
        playlist.search = Mock(return_value=None)

        sync(History(), playlist, overrides=overrides, tidal=True)

        self.assertEqual(playlist.uris, ["123"])
        self.assertTrue(session.get.call_args.args[0].endswith("/tidal-book"))
        session.post.assert_not_called()

    def test_trim_preserves_newer_occurrence_and_rerun_does_not_append(self):
        playlist = TidalPlaylist()
        playlist.append(["repeat", *["other"] * 199])
        history = History()

        sync(history, playlist, tidal=True)
        self.assertEqual(len(playlist.uris), 200)
        self.assertEqual(playlist.uris.count("repeat"), 1)
        self.assertEqual(playlist.occurrences[-1], "entry-200")
        sync(history, playlist, tidal=True)
        self.assertEqual(playlist.writes, ["append", "append"])

    def test_rate_limited_search_keeps_failed_play_eligible(self):
        playlist = TidalPlaylist()
        base_search = playlist.search
        playlist.search = Mock(side_effect=["repeat", HttpError("TIDAL", "GET", 429)])
        history = History()
        history.text *= 2

        with self.assertRaisesRegex(SyncError, "retried"):
            sync(history, playlist, tidal=True)
        self.assertEqual(history.state["positions"], {"late": 1})
        playlist.search = base_search
        sync(history, playlist, tidal=True)
        self.assertEqual(playlist.uris, ["repeat", "repeat"])

    def test_timeout_after_append_is_reconciled_without_a_duplicate(self):
        playlist = TidalPlaylist()
        append = playlist.append

        def append_then_timeout(ids):
            append(ids)
            raise SyncError("response timed out")

        playlist.append = append_then_timeout
        history = History()
        with self.assertRaisesRegex(SyncError, "timed out"):
            sync(history, playlist, tidal=True)
        self.assertIn("pending", history.state)
        sync(history, playlist, tidal=True)
        self.assertEqual(playlist.uris, ["repeat"])
        self.assertNotIn("pending", history.state)
