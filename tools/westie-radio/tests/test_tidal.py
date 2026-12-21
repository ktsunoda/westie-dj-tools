from unittest import TestCase
from unittest.mock import Mock, patch

from test_sync import History, Playlist
from shared.tidal import Tidal, TidalTrackOverrides
from westie_radio import HttpError, SyncError, sync


class TidalPlaylist(Playlist):
    def __init__(self):
        super().__init__()
        self.occurrences = []

    def search(self, artist, title, remix, *, duration_ms=None):
        return super().search(artist, title, remix)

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
    def test_sync_appends_in_batches_of_at_most_fifty(self):
        history = History()
        history.text *= 101
        playlist = TidalPlaylist()
        batch_sizes = []

        def record_append(ids):
            batch_sizes.append(len(ids))
            TidalPlaylist.append(playlist, ids)

        with patch.object(playlist, "append", side_effect=record_append):
            sync(history, playlist, tidal=True)
        self.assertEqual(batch_sizes, [50, 50, 1])
        self.assertEqual(playlist.uris, ["repeat"] * 101)
        self.assertEqual(history.state["positions"]["late"], 101)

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
        self.assertEqual(request.call_args.kwargs["params"]["filter[query]"], "Artist Song (Live)")
        tracks[1]["attributes"].update(title="Song", version="Live")
        self.assertEqual(tidal.search("Artist", "Song", "Live"), "live")
        self.assertEqual(tidal.search("Artist", "Song", ""), "studio")
        self.assertEqual(tidal.search("Artist", "Song", "Acoustic"), "studio")

    def test_same_title_versions_prefer_studio_and_use_catalog_order(self):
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
        self.assertEqual(tidal.search("Earth, Wind & Fire", "September", ""), "single")
        links.pop()
        self.assertEqual(tidal.search("Earth, Wind & Fire", "September", ""), "single")
        links.pop()
        self.assertEqual(tidal.search("Earth, Wind & Fire", "September", ""), "live")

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

    def test_tidal_override_accepts_universal_share_links(self):
        overrides = TidalTrackOverrides(Mock(), "book")
        for url in (
            "https://tidal.com/track/5119959",
            "https://tidal.com/track/5119959/u",
            "https://tidal.com/browse/track/5119959/u/?foo=bar",
        ):
            with self.subTest(url=url):
                self.assertEqual(overrides.parse_track_url(url), "5119959")
        self.assertIsNone(overrides.parse_track_url("https://tidal.com/track/5119959/other"))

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

    def test_matcher_reuses_recording_rules_with_tidal_metadata(self):
        def candidate(track_id, title, *artists, **fields):
            attributes = {"title": title, "availability": ["STREAM"], **fields}
            album = attributes.pop("album", None)
            return (
                {"id": track_id, "type": "tracks", "attributes": attributes,
                 "relationships": {"artists": {"data": [{"id": name} for name in artists]},
                                   "albums": {"data": [{"id": album}] if album else []}}},
                [{"id": name, "type": "artists", "attributes": {"name": name}} for name in artists]
                + ([{"id": album, "type": "albums", "attributes": {"title": album}}] if album else []),
            )

        def search(*candidates):
            tracks = [track for track, _ in candidates]
            included = [*tracks, *(item for _, linked in candidates for item in linked)]
            request = Mock()
            request.return_value.json.return_value = {
                "data": [{"relationships": {"tracks": {
                    "data": [{"id": track["id"]} for track in tracks],
                }}}],
                "included": included,
            }
            return Tidal(request, "playlist", "US").search

        album_version = candidate("album-version", "Booty Music", "Git Fresh", version="Album Version (Explicit)")
        self.assertEqual(search(album_version)("Git Fresh", "Booty Music", ""), "album-version")

        live = candidate("live", "Free Fallin'", "John Mayer",
                         version="Live at the Nokia Theatre, Los Angeles, CA - December 2007")
        studio = candidate("studio", "Free Fallin'", "John Mayer")
        self.assertEqual(search(live)("John Mayer", "Free Fallin' (Live)", ""), "live")
        self.assertEqual(search(studio, live)("John Mayer", "Free Fallin' (Live)", ""), "live")

        plain = candidate("plain", "Song", "Artist", duration="PT3M")
        longer = candidate("longer", "Song", "Artist", duration="PT3M12.5S")
        self.assertEqual(search(plain, longer)("Artist", "Song", "", duration_ms=192500), "longer")
        self.assertEqual(search(plain, longer)("Artist", "Song", "", duration_ms=210000), "plain")

        explicit = candidate("explicit", "One, Two Step", "Ciara", explicit=True, duration="PT3M")
        clean = candidate("clean", "One, Two Step", "Ciara", explicit=False, duration="PT3M")
        self.assertEqual(search(explicit, clean)("Ciara", "1, 2 Step", ""), "clean")
        self.assertEqual(search(explicit, clean)("Ciara", "1, 2 Step (Explicit)", ""), "explicit")

        featured = candidate("featured", "Song", "Artist", "Guest")
        self.assertEqual(search(plain, featured)("Artíst", "Song [feat. Guest]", ""), "featured")
        self.assertEqual(search(plain)("Artíst", "Song [feat. Guest]", ""), "plain")
        guest_in_title = candidate("title-credit", "Song (feat. Guest)", "Artist")
        self.assertEqual(search(plain, guest_in_title)("Artist", "Song (feat. Guest)", ""), "title-credit")

        acoustic = candidate("acoustic", "Song", "Artist", album="Album Acoustic")
        self.assertEqual(search(plain, acoustic)("Artist", "Song (Acoustic Version)", ""), "acoustic")
        self.assertEqual(search(plain)("Artist", "Song (Named Remix)", ""), "plain")
        self.assertEqual(search(plain)("Artist", "Song (Short Edit)", ""), "plain")

        cover = candidate("cover", "Song", "Cover Artist")
        self.assertEqual(search(plain, cover)("Cover Artist", "Song (Artist Cover)", ""), "cover")
        self.assertIsNone(search(plain)("Cover Artist", "Song (Artist Cover)", ""))

    def test_search_bounds_fallback_queries(self):
        request = Mock()
        request.return_value.json.return_value = {"data": []}
        tidal = Tidal(request, "playlist", "US")

        self.assertIsNone(tidal.search("Artist & Guest", "Song (feat. Guest)", "Live"))

        queries = [call.kwargs["params"]["filter[query]"] for call in request.call_args_list]
        self.assertEqual(len(queries), 4)
        self.assertEqual(len(set(queries)), len(queries))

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
