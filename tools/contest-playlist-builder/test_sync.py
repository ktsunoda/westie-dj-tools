import json
import unittest
from unittest.mock import Mock, call

from sync import (
    DIVISIONS, PENDING_HEADER, Spotify, SyncError, checked_json, load_playlist_ids, matching_duration,
    source_lists, sync, tail_overlap,
)


def history(artist, title, label):
    return [artist, title, *[""] * 8, label]


class SyncTests(unittest.TestCase):
    def test_spotify_429_reports_quota_reason_and_retry_delay(self):
        response = Mock(ok=False, status_code=429, headers={"Retry-After": "10066"})
        response.json.return_value = {"error": {"reason": "QUOTA_EXCEEDED"}}
        with self.assertRaisesRegex(SyncError, "reason=QUOTA_EXCEEDED; Retry-After=10066s"):
            checked_json(response, "Spotify track search")

    def test_spotify_429_handles_non_json_without_logging_response_content(self):
        response = Mock(ok=False, status_code=429, headers={})
        response.json.side_effect = ValueError("body is not JSON")
        with self.assertRaisesRegex(SyncError, "reason=unknown; Retry-After=unknown"):
            checked_json(response, "Spotify playlist append")

    def setUp(self):
        self.sheets = Mock()
        self.sheets.tabs.return_value = {"2011", "2025", "2012", "notes"}
        self.spotify = Mock()
        self.playlist_ids = {division: f"{index:022d}" for index, division in enumerate(DIVISIONS)}
        self.state = [["Division", "Last row"]] + [
            [division, 2 if division == "All Star" else 1] for division in reversed(DIVISIONS)
        ]
        self.headers = [[["Artist", "Title", *[""] * 8, "Competition"]]] * 2
        self.original = [[], [], [], [], [["A", "Old"]], []]
        self.history = [
            [history("A", "Old", "ALL-STARS")],
            [
                history("A", "Old", "All Star Newcomer"),
                history("B", "New (Clean edit)", "All Star"),
                history("C", "Missing", "All-Star"),
            ],
        ]

    def test_check_verifies_saved_prefix_without_writing(self):
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *self.original, []]]
        sync(self.sheets, self.spotify, "source", "output", check=True)
        self.sheets.read.assert_any_call("source", ["'2012'!A2:K", "'2025'!A2:K"])
        self.sheets.write.assert_not_called()
        self.spotify.search.assert_not_called()

    def test_retry_check_uses_override_without_writing_and_keeps_old_tail(self):
        old = self.original
        old[4] += [["B", "stale row overwritten"], ["C", "old tail"], ["D", "old tail"]]
        old[0] = [["A", "Old"]]
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *old]]
        self.spotify.search.side_effect = ["old", "new", None, None]
        self.spotify.tail.side_effect = [["unrelated"], ["unrelated", "new"]]
        overrides = Mock()
        overrides.load.return_value = {("D", "old tail"): "override"}
        with self.assertLogs(level="INFO") as logs:
            sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids,
                 retry_check=True, overrides=overrides)
        self.assertIn("All Star: 1/2 resolved tracks match the playlist tail in order "
                      "(1 unresolved songs, 0 unreadable playlist items); review before retrying",
                      "\n".join(logs.output))
        self.assertEqual([call.args for call in self.spotify.search.call_args_list],
                         [("A", "Old"), ("B", "New (Clean edit)"), ("C", "Missing"), ("D", "old tail")])
        self.spotify.tail.assert_has_calls([
            call(self.playlist_ids["Newcomer"], 1), call(self.playlist_ids["All Star"], 2)])
        self.sheets.write.assert_not_called()
        self.sheets.append_failures.assert_not_called()
        overrides.resolve_miss.assert_not_called()
        self.spotify.add.assert_not_called()

    def test_retry_check_refuses_changed_saved_prefix_before_spotify(self):
        self.original[4] = [["Other", "Old"]]
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *self.original]]
        with self.assertRaisesRegex(SyncError, "All Star.*saved sheet row 2"):
            sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids,
                 retry_check=True)
        self.spotify.search.assert_not_called()
        self.spotify.tail.assert_not_called()
        self.sheets.write.assert_not_called()

    def test_tail_overlap_uses_order_suffix_and_occurrences(self):
        self.assertEqual(tail_overlap(["a", "b", "a"], ["x", "a", "b", "a"]), 3)
        self.assertEqual(tail_overlap(["a", "b", "a"], ["x", "a", "b"]), 2)
        self.assertEqual(tail_overlap(["a", "b", "a"], ["a", "b", "a", "b"]), 2)
        self.assertEqual(tail_overlap(["a", "b", "a"], ["a", "b", "a", "x"]), 0)
        self.assertEqual(tail_overlap(["a", "a", "b"], [None, "a", "a"]), 2)
        self.assertEqual(tail_overlap(["a"], []), 0)
        self.assertEqual(tail_overlap([], ["a"]), 0)

    def test_spotify_tail_reads_only_needed_pages(self):
        spotify = Spotify(Mock())
        spotify.request = Mock(side_effect=[
            {"snapshot_id": "s"},
            {"total": 120},
            {"total": 120, "items": [{"item": {"uri": str(i)}} for i in range(67, 117)]},
            {"total": 120, "items": [{"item": None}, {"track": {"uri": "legacy"}}, {"item": {"uri": "last"}}]},
            {"snapshot_id": "s"},
        ])
        self.assertEqual(spotify.tail("id", 53), [str(i) for i in range(67, 117)] + [None, "legacy", "last"])
        self.assertEqual(spotify.request.call_args_list, [
            call("GET", "playlists/id", "Spotify playlist snapshot", params={"fields": "snapshot_id"}),
            call("GET", "playlists/id/items", "Spotify playlist items", params={"offset": 0, "limit": 1}),
            call("GET", "playlists/id/items", "Spotify playlist items", params={"offset": 67, "limit": 50}),
            call("GET", "playlists/id/items", "Spotify playlist items", params={"offset": 117, "limit": 3}),
            call("GET", "playlists/id", "Spotify playlist snapshot", params={"fields": "snapshot_id"}),
        ])

    def test_spotify_tail_rejects_changed_snapshot(self):
        spotify = Spotify(Mock())
        spotify.request = Mock(side_effect=[
            {"snapshot_id": "first"}, {"total": 0}, {"snapshot_id": "second"},
        ])
        with self.assertRaisesRegex(SyncError, "playlist changed"):
            spotify.tail("id", 1)

    def test_source_uses_competition_header_on_each_year_tab(self):
        self.sheets.tabs.return_value = {"2025", "2026"}
        older = ["Artist", "Title", *[""] * 8, "Competition"]
        newer = ["Artist", "Title", *[""] * 7, " Competition ", "Spotify"]
        self.sheets.read.side_effect = [
            [[older], [newer]],
            [[history("A", "Old", "Novice")],
             [["B", "New", *[""] * 7, "Novice", "Newcomer"]]],
        ]
        lists, labels = source_lists(self.sheets, "source")
        self.assertEqual(lists["Novice"], [["A", "Old"], ["B", "New"]])
        self.assertEqual(lists["Newcomer"], [])
        self.assertEqual(labels, ["Novice"])
        self.sheets.read.assert_called_with("source", ["'2025'!A2:K", "'2026'!A2:J"])

    def test_source_uses_displayed_text_for_time_formatted_title(self):
        self.sheets.tabs.return_value = {"2026"}
        header = ["Artist", "Title", *[""] * 7, "Competition", "Spotify"]
        self.sheets.read.side_effect = [
            [[header]],
            [[["Matt Wertz", 0.22152777777777777, *[""] * 7, "Novice"]]],
            [[["5:19"]]],
        ]
        lists, _ = source_lists(self.sheets, "source")
        self.assertEqual(lists["Novice"], [["Matt Wertz", "5:19"]])
        self.sheets.read.assert_called_with(
            "source", ["'2026'!B2"], render_option="FORMATTED_VALUE",
        )

    def test_sync_passes_history_duration_without_changing_output_rows(self):
        for columns in self.headers:
            columns[0][2] = "Duration"
        self.history[1][1][2] = "3:26"
        self.history[1][2][2] = 210 / 86400
        refreshed = [[], [], [], [], [["A", "Old"], ["B", "New (Clean edit)"], ["C", "Missing"]], []]
        self.history[1][0][10] = "All Star"
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *self.original, []], [[]], refreshed]
        self.spotify.search.side_effect = ["spotify:track:new", None]
        sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids)
        self.assertEqual([call.kwargs["duration_ms"] for call in self.spotify.search.call_args_list],
                         [206000, 210000])
        self.sheets.write.assert_any_call("output", {"'All Star'!A2:B": refreshed[4]})

    def test_matching_duration_allows_rounding_but_rejects_different_edits(self):
        self.assertEqual(matching_duration({211000, 212000}), 211500)
        self.assertIsNone(matching_duration({211000, 230000}))
        self.assertIsNone(matching_duration(set()))

    def test_missing_competition_header_fails_before_output_writes(self):
        self.sheets.tabs.return_value = {"2026"}
        self.sheets.read.return_value = [[["Artist", "Title", "Spotify"]]]
        with self.assertRaisesRegex(SyncError, "2026.*Competition header"):
            sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids)
        self.sheets.write.assert_not_called()

    def test_changed_prefix_stops_before_writes(self):
        self.original[4] = [["Other", "Old"]]
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *self.original, []]]
        with self.assertRaisesRegex(SyncError, "All Star.*saved sheet row 2"):
            sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids)
        self.sheets.write.assert_not_called()
        self.spotify.search.assert_not_called()

    def test_resumes_at_next_row_and_updates_existing_counter(self):
        self.history[1][0][10] = "All Star"
        refreshed = [[], [], [], [], [["A", "Old"], ["B", "New (Clean edit)"], ["C", "Missing"]], []]
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *self.original, []], [[]], refreshed]
        self.spotify.search.side_effect = ["spotify:track:new", None]
        sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids)
        self.assertEqual([call.args for call in self.spotify.search.call_args_list],
                         [("B", "New (Clean edit)"), ("C", "Missing")])
        self.sheets.write.assert_any_call("output", {"'All Star'!A2:B": refreshed[4]})
        self.spotify.add.assert_called_once_with(self.playlist_ids["All Star"], ["spotify:track:new"])
        self.assertEqual(self.sheets.append_failures.call_args.args[1][0][:3],
                         ["All Star", "C", "Missing"])
        self.sheets.write.assert_called_with("output", {"'Spotify Sync State'!B3:C3": [[4, ""]]})

    def test_checks_shared_overrides_only_for_spotify_misses(self):
        self.history[1][0][10] = "All Star"
        refreshed = [[], [], [], [], [["A", "Old"], ["B", "New (Clean edit)"], ["C", "Missing"]], []]
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *self.original], [[]], refreshed]
        self.spotify.search.side_effect = ["spotify:track:new", None]
        overrides = Mock()
        overrides.resolve_miss.return_value = "spotify:track:override"

        sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids,
             overrides=overrides)

        overrides.resolve_miss.assert_called_once_with("C", "Missing")
        self.spotify.add.assert_called_once_with(
            self.playlist_ids["All Star"], ["spotify:track:new", "spotify:track:override"],
        )
        self.sheets.append_failures.assert_not_called()

    def test_append_error_leaves_existing_counter(self):
        self.history[1] = self.history[1][1:2]
        refreshed = [[], [], [], [], [["A", "Old"], ["B", "New (Clean edit)"]], []]
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *self.original, []], [[]], refreshed]
        self.spotify.search.return_value = "spotify:track:new"
        self.spotify.add.side_effect = SyncError("Spotify playlist append failed")
        with self.assertRaisesRegex(SyncError, "playlist append"):
            sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids)
        writes = [request.args[1] for request in self.sheets.write.call_args_list]
        self.assertEqual(writes[0], {"'All Star'!A2:B": refreshed[4]})
        self.assertEqual(writes[1]["'Spotify Sync State'!C1"], [[PENDING_HEADER]])
        self.assertEqual(json.loads(writes[1]["'Spotify Sync State'!C3"][0][0])["through_row"], 3)
        self.assertEqual(len(writes), 2)

    def test_failed_checkpoint_blocks_second_attempt_before_any_write(self):
        self.history[1] = self.history[1][1:2]
        refreshed = [[], [], [], [], [["A", "Old"], ["B", "New (Clean edit)"]], []]
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *self.original],
                                       [[]], refreshed]
        self.sheets.write.side_effect = [None, None, SyncError("checkpoint unavailable")]
        self.spotify.search.return_value = "spotify:track:new"
        with self.assertRaisesRegex(SyncError, "checkpoint unavailable"):
            sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids)
        marker = self.sheets.write.call_args_list[1].args[1]["'Spotify Sync State'!C3"][0][0]
        self.state[0].append(PENDING_HEADER)
        self.state[2].append(marker)
        self.sheets.reset_mock()
        self.spotify.reset_mock()
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *refreshed]]
        with self.assertRaisesRegex(SyncError, "Interrupted playlist write needs review for All Star"):
            sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids)
        self.sheets.write.assert_not_called()
        self.spotify.search.assert_not_called()
        self.spotify.add.assert_not_called()
        self.sheets.read.side_effect = [self.headers, self.history, [self.state, *refreshed]]
        self.spotify.tail.return_value = ["spotify:track:new"]
        with self.assertLogs(level="INFO") as logs:
            sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids,
                 retry_check=True)
        self.assertIn("interrupted write recorded for 1 tracks through row 3", "\n".join(logs.output))
        self.assertIn("1/1 resolved tracks match", "\n".join(logs.output))
        self.sheets.write.assert_not_called()
        self.spotify.add.assert_not_called()

    def test_sync_preserves_a_formula_that_looks_empty_in_reserved_column(self):
        for header in ("", PENDING_HEADER):
            with self.subTest(header=header):
                self.state[0][2:] = [header]
                self.sheets.read.side_effect = [
                    self.headers, self.history, [self.state, *self.original],
                    [[[header], ['=""']]],
                ]
                with self.assertRaisesRegex(SyncError, "column C is in use"):
                    sync(self.sheets, self.spotify, "source", "output", playlist_ids=self.playlist_ids)
                self.sheets.write.assert_not_called()
                self.spotify.add.assert_not_called()

    def test_playlist_config_requires_six_distinct_ids(self):
        self.assertEqual(load_playlist_ids(json.dumps(self.playlist_ids)), self.playlist_ids)
        invalid = (None, "{", "[]", "{}", json.dumps(dict(self.playlist_ids, Novice="bad")),
                   json.dumps(dict(self.playlist_ids, Novice=self.playlist_ids["Newcomer"])))
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaisesRegex(SyncError, "SPOTIFY_PLAYLIST_IDS"):
                load_playlist_ids(raw)

    def test_missing_playlist_targets_stops_before_sheets_calls(self):
        with self.assertRaisesRegex(SyncError, "playlist targets are required"):
            sync(self.sheets, self.spotify, "source", "output")
        self.sheets.tabs.assert_not_called()
        self.sheets.write.assert_not_called()

    def test_spotify_search_falls_back_to_album_recording_for_clean_edit(self):
        session = Mock()
        spotify = Spotify(session)
        spotify.access_token = "test-token"
        session.request.return_value.json.return_value = {"tracks": {"items": [
            {"uri": "spotify:track:album", "name": "Song",
             "artists": [{"name": "Artist"}]},
        ]}}
        self.assertEqual(spotify.search("Artist", "Song (Clean Edit)"), "spotify:track:album")

    def test_explicit_notes_do_not_require_an_explicit_catalog_flag(self):
        session = Mock()
        spotify = Spotify(session)
        spotify.access_token = "test-token"
        session.request.return_value.json.return_value = {"tracks": {"items": [{
            "uri": "spotify:track:match", "name": "Don't Wanna Go Home",
            "artists": [{"name": "Jason Derulo"}], "explicit": False,
        }]}}
        self.assertEqual(spotify.search("Jason Derülo", "Don't Wanna Go Home (Explicit)"),
                         "spotify:track:match")

    def test_spotify_search_uses_shared_matcher_and_preserves_version(self):
        session = Mock()
        spotify = Spotify(session)
        spotify.access_token = "test-token"
        session.request.return_value.json.return_value = {
            "tracks": {"items": [
                {"uri": "spotify:track:studio", "name": "Song",
                 "artists": [{"name": "Current Name (Former Name)"}]},
                {"uri": "spotify:track:acoustic", "name": "Song - Acoustic",
                 "artists": [{"name": "Current Name (Former Name)"}]},
            ]},
        }
        self.assertEqual(spotify.search("Former Name", "Song (Acoustic)"),
                         "spotify:track:acoustic")
        method, url = session.request.call_args.args
        self.assertEqual((method, url), ("GET", "https://api.spotify.com/v1/search"))


if __name__ == "__main__":
    unittest.main()
