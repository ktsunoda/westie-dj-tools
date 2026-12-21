import unittest
from datetime import date
from unittest.mock import Mock

import sync


class SyncTests(unittest.TestCase):
    def test_blank_workbook_bootstraps_inventory_and_all_views(self):
        session = Mock()
        session.get.side_effect = [
            Mock(status_code=400, ok=False),
            Mock(ok=True, **{"json.return_value": {"sheets": [{"properties": {
                "sheetId": 0, "title": "Sheet1", "sheetType": "GRID",
                "gridProperties": {"rowCount": 1000, "columnCount": 26},
            }}]}}),
            Mock(ok=True, **{"json.return_value": {}}),
        ]
        self.assertEqual(sync.PlaylistSheet(session, "workbook").read(initialize=True), (True, {}))
        sheet_check = session.get.call_args
        self.assertTrue(sheet_check.args[0].endswith("/values/%27Sheet1%27"))
        self.assertEqual(sheet_check.kwargs["params"], {"valueRenderOption": "FORMULA"})
        session.post.assert_called_once()
        batch = session.post.call_args.kwargs["json"]["requests"]
        self.assertEqual(batch[0]["updateSpreadsheetProperties"]["properties"]["title"], "SwingStation Sync")
        self.assertEqual(batch[1]["updateSheetProperties"]["properties"]["title"], "Spotify Playlists")
        filters = [r["addFilterView"]["filter"] for r in batch if "addFilterView" in r]
        self.assertEqual(filters, [{
            "title": "Needs Action",
            "range": {"sheetId": 0, "startRowIndex": 0, "startColumnIndex": 0,
                      "endColumnIndex": len(sync.HEADERS)},
            "filterSpecs": [{
                "columnIndex": 5,
                "filterCriteria": {"condition": {
                    "type": "CUSTOM_FORMULA",
                    "values": [{"userEnteredValue": '=OR(INDEX($F:$F,ROW())="⏸️",INDEX($F:$F,ROW())="⚠️",INDEX($F:$F,ROW())="❌")'}],
                }},
            }],
        }, {
            "title": "Backlog",
            "range": {"sheetId": 0, "startRowIndex": 0, "startColumnIndex": 0,
                      "endColumnIndex": len(sync.HEADERS)},
            "filterSpecs": [{
                "columnIndex": 5,
                "filterCriteria": {"condition": {
                    "type": "CUSTOM_FORMULA",
                    "values": [{"userEnteredValue": '=INDEX($F:$F,ROW())="🤔"'}],
                }},
            }],
        }])
        self.assertEqual(
            [r["addSheet"]["properties"]["title"] for r in batch if "addSheet" in r],
            ["Needs Action", "Pending", "Backlog", "On SwingStation"],
        )
        cells = [r["updateCells"]["rows"] for r in batch if "updateCells" in r]
        for rows in cells:
            self.assertEqual(
                [cell["userEnteredValue"]["stringValue"] for cell in rows[0]["values"]], sync.HEADERS
            )
        self.assertEqual(
            [rows[1]["values"][0]["userEnteredValue"]["formulaValue"] for rows in cells[1:]],
            [
                """=IFNA(FILTER('Spotify Playlists'!A:G,('Spotify Playlists'!F:F="⏸️")+('Spotify Playlists'!F:F="⚠️")+('Spotify Playlists'!F:F="❌")),"Nothing needs action")""",
                """=IFNA(FILTER('Spotify Playlists'!A:G,('Spotify Playlists'!F:F="▶️")+('Spotify Playlists'!F:F="⚠️")),"Nothing is pending")""",
                """=IFNA(FILTER('Spotify Playlists'!A:G,('Spotify Playlists'!F:F="🤔")),"Nothing in the backlog")""",
                """=IFNA(FILTER('Spotify Playlists'!A:G,('Spotify Playlists'!F:F="✅")),"Nothing on SwingStation yet")""",
            ],
        )
        view_ids = {
            r["addSheet"]["properties"]["title"]: r["addSheet"]["properties"]["sheetId"]
            for r in batch if "addSheet" in r
        }
        def widths(sheet_id):
            return [
                r["updateDimensionProperties"]["properties"]["pixelSize"]
                for r in batch if "updateDimensionProperties" in r and "pixelSize" in r["updateDimensionProperties"]["properties"]
                and r["updateDimensionProperties"]["range"]["sheetId"] == sheet_id
            ]
        self.assertEqual(widths(view_ids["Backlog"]), widths(view_ids["Needs Action"]))
        self.assertEqual(
            [cell["userEnteredFormat"] for cell in cells[3][0]["values"]],
            [cell["userEnteredFormat"] for cell in cells[1][0]["values"]],
        )
        validation = [r["setDataValidation"] for r in batch if "setDataValidation" in r]
        self.assertEqual(len(validation), 1)
        self.assertEqual(
            [option["userEnteredValue"] for option in validation[0]["rule"]["condition"]["values"]],
            ["⏸️", "▶️", "⚠️", "❌", "🤔", "🚫", "✅"],
        )
        self.assertEqual(validation[0]["range"], {
            "sheetId": 0, "startRowIndex": 1, "startColumnIndex": 5, "endColumnIndex": 6,
        })

    def test_bootstrap_preserves_nonempty_and_multi_tab_workbooks(self):
        grid_tab = {"properties": {"sheetId": 0, "title": "Sheet1", "sheetType": "GRID"}}
        for tabs, values in (([grid_tab, grid_tab], []), ([grid_tab], [["=IF(TRUE,\"\",1)"]])):
            with self.subTest(tabs=tabs, values=values):
                session = Mock()
                session.get.side_effect = [
                    Mock(status_code=400, ok=False),
                    Mock(ok=True, **{"json.return_value": {"sheets": tabs}}),
                    Mock(ok=True, **{"json.return_value": {"values": values}}),
                ]
                with self.assertRaisesRegex(RuntimeError, "requires .*empty"):
                    sync.PlaylistSheet(session, "workbook").read(initialize=True)
                session.post.assert_not_called()

    def test_existing_workbook_migrates_snapshot_column_and_view_formulas(self):
        session = Mock()
        session.get.side_effect = [
            Mock(ok=True, **{"json.return_value": {"values": [sync.LEGACY_HEADERS]}}),
            Mock(ok=True, **{"json.return_value": {"sheets": [
                {"properties": {"sheetId": 0, "title": "Spotify Playlists"},
                 "filterViews": [{"title": "Backlog", "filterViewId": 42}]},
                {"properties": {"sheetId": 1, "title": "Pending"}},
            ]}}),
            Mock(ok=True, **{"json.return_value": {"values": [sync.HEADERS]}}),
        ]
        self.assertEqual(sync.PlaylistSheet(session, "workbook").read(initialize=True), (True, {}))
        batch = session.post.call_args.kwargs["json"]["requests"]
        inserts = [r["insertDimension"]["range"] for r in batch if "insertDimension" in r]
        self.assertEqual(inserts, [
            {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 3, "endIndex": 4}
            for sheet_id in (0, 1)
        ])
        filter_update = next(r["updateFilterView"] for r in batch if "updateFilterView" in r)
        self.assertEqual(filter_update["filter"]["filterSpecs"][0]["columnIndex"], 5)
        formulas = [cell["userEnteredValue"]["formulaValue"]
                    for request in batch if "updateCells" in request
                    for row in request["updateCells"]["rows"] for cell in row["values"]
                    if "formulaValue" in cell["userEnteredValue"]]
        self.assertIn(sync.view_formula((sync.APPROVED, sync.WARNING), "Nothing is pending"), formulas)

    def test_inventory_baselines_done_without_overwriting_existing_snapshot(self):
        sheet = Mock()
        sheet.read.return_value = True, {
            "baseline": (2, ["baseline", "Event", "url", "", "Public", sync.DONE, ""]),
            "changed": (3, ["changed", "Event", "url", "old", "Public", sync.DONE, ""]),
            "paused": (4, ["paused", "Event", "url", "", "Public", sync.PAUSED, ""]),
        }
        sync.refresh_inventory(sheet, {
            key: ["Event", "url", "Public", "new"] for key in sheet.read.return_value[1]
        })
        sheet.write.assert_called_once_with([
            {"range": "'Spotify Playlists'!D2", "values": [["new"]]},
        ])

    def test_changed_published_playlist_replaces_and_advances_snapshot(self):
        sheet, session = Mock(), Mock()
        row = ["id", "2026.11.01 Event (01:00)", "url", "old", "Public", sync.DONE, ""]
        sheet.read.return_value = True, {"id": (2, row)}
        response = {"sets": [{"id": "existing", "action": "replaced"}], "removed": []}
        session.post.side_effect = [
            Mock(ok=True, status_code=200, **{"json.return_value": response}),
            Mock(ok=True, status_code=201, **{"json.return_value": response}),
        ]
        event = {"id": "event-id", "type": "convention", "name": "Event"}
        sync.process_queue(sheet, session, "key", {"id": [*row[1:3], "Public", "new"]},
                           lambda: {"event": [event]})
        self.assertEqual(session.post.call_count, 2)
        self.assertTrue(session.post.call_args_list[0].args[0].endswith("?dry_run=true"))
        self.assertTrue(session.post.call_args.kwargs["json"]["replace"])
        sheet.write.assert_called_once_with([{"range": "'Spotify Playlists'!D2", "values": [["new"]]}])

    def test_replacement_preview_created_does_not_publish_or_advance_snapshot(self):
        sheet, session = Mock(), Mock()
        row = ["id", "2026.11.01 Event (01:00)", "url", "old", "Public", sync.DONE, ""]
        sheet.read.return_value = True, {"id": (2, row)}
        session.post.return_value = Mock(ok=True, status_code=200, **{
            "json.return_value": {"sets": [{"id": None, "action": "created"}], "removed": []},
        })
        event = {"id": "event-id", "type": "convention", "name": "Event"}
        sync.process_queue(sheet, session, "key", {"id": [*row[1:3], "Public", "new"]},
                           lambda: {"event": [event]})
        session.post.assert_called_once()
        sheet.write.assert_called_once_with([{
            "range": "'Spotify Playlists'!F2:G2",
            "values": [[sync.ERROR, "SwingStation could not match an existing set for replacement"]],
        }])

    def test_unchanged_done_and_absent_done_do_not_publish(self):
        sheet, session, events = Mock(), Mock(), Mock()
        row = ["id", "2026.11.01 Event", "url", "same", "Public", sync.DONE, ""]
        sheet.read.return_value = True, {"id": (2, row), "absent": (3, row)}
        sync.process_queue(sheet, session, "key", {"id": [*row[1:3], "Public", "same"]}, events)
        session.post.assert_not_called()
        events.assert_not_called()
        sheet.write.assert_not_called()

    def test_retry_of_timed_out_replacement_keeps_snapshot_until_success(self):
        sheet, session = Mock(), Mock()
        row = ["id", "2026.11.01 Event (01:00)", "url", "old", "Public", sync.DONE, ""]
        sheet.read.return_value = True, {"id": (2, row)}
        event = {"id": "event-id", "type": "convention", "name": "Event"}
        response = {"sets": [{"id": "existing", "action": "replaced"}], "removed": []}
        preview = Mock(ok=True, status_code=200, **{"json.return_value": response})
        session.post.side_effect = [preview, sync.requests.Timeout()]
        playlists = {"id": [*row[1:3], "Public", "new"]}
        sync.process_queue(sheet, session, "key", playlists, lambda: {"event": [event]})
        update = sheet.write.call_args.args[0]
        self.assertEqual(len(update), 1)
        self.assertEqual(update[0]["range"], "'Spotify Playlists'!F2:G2")
        self.assertEqual(update[0]["values"][0][0], sync.WARNING)
        row[5:7] = update[0]["values"][0]
        sheet.reset_mock()
        session.post.side_effect = [preview, Mock(status_code=201, **{"json.return_value": response})]
        sync.process_queue(sheet, session, "key", playlists, lambda: {"event": [event]})
        sheet.write.assert_called_once_with([
            {"range": "'Spotify Playlists'!D2", "values": [["new"]]},
            {"range": "'Spotify Playlists'!F2:G2", "values": [[sync.DONE, ""]]},
        ])

    def test_title_formats_and_invalid_dates(self):
        for title in ("2026.06.16 Event", "2026-06-16 Event", "16.06.2026 Event"):
            with self.subTest(title=title):
                self.assertEqual(sync.parse_title(title), (date(2026, 6, 16), "Event", None))
        for title in ("2026.02.30 Event", "2026-06-16", "2026-06-16 - 2026-06-17 Event"):
            with self.subTest(title=title), self.assertRaises(ValueError):
                sync.parse_title(title)

    def test_inventory_preserves_existing_decisions_and_checks_privacy_first(self):
        sheet = Mock()
        sheet.read.return_value = (
            True,
            {"old": (2, ["old", "Before", "url", "", "Public", sync.IGNORED, "My choice"])},
        )
        events = Mock(return_value={"local social": [{"type": "local event"}]})
        sync.refresh_inventory(
            sheet,
            {
                "old": ["After", "url", "Public", "snapshot"],
                "public": ["2026.11.01 Local Social", "url", "Public", "snapshot"],
                "private": ["Private", "url", "Private", "snapshot"],
            },
            get_auto_approval_events=events,
        )
        sheet.write.assert_called_once_with(
            [{"range": "'Spotify Playlists'!B2:C2", "values": [["After", "url"]]}]
        )
        sheet.insert_at_top.assert_called_once_with(
            [
                ["public", "2026.11.01 Local Social", "url", "", "Public", sync.APPROVED, ""],
                ["private", "Private", "url", "", "Private", sync.IGNORED, "Private playlist"],
            ]
        )
        self.assertEqual([item[0] for item in sheet.method_calls], ["read", "write", "insert_at_top"])

    def test_auto_approval_requires_a_full_date_and_unique_local_event(self):
        events = {
            "local social": [{"type": "local event"}],
            "convention": [{"type": "convention"}],
            "ambiguous": [{"type": "local event"}, {"type": "local event"}],
        }
        cases = [
            ("Road Trip", sync.IGNORED, "No set date"),
            ("2026.02.30 Local Social", sync.PAUSED, "Check date"),
            ("06/07/2026 Local Social", sync.PAUSED, "Check date"),
            ("2026-11-01 Local Social Practice", sync.PAUSED, "Event not found"),
            ("2026-11-01 Ambiguous", sync.PAUSED, "Multiple"),
            ("2026-11-01 Convention", sync.PAUSED, "Event type is not eligible"),
            ("2026-11-01 LOCAL  Social", sync.APPROVED, ""),
        ]
        for title, expected_status, expected_reason in cases:
            with self.subTest(title=title):
                status, reason = sync.initial_status(title, "Public", lambda: events)
                self.assertEqual(status, expected_status)
                self.assertTrue(reason.startswith(expected_reason))
        self.assertEqual(sync.initial_status("Road Trip", "Public", None), (sync.PAUSED, ""))
        lookup = Mock()
        self.assertEqual(
            sync.initial_status("2026-11-01 Local Social", "Private", lookup),
            (sync.IGNORED, "Private playlist"),
        )
        lookup.assert_not_called()

    def test_new_playlists_are_inserted_below_header_in_one_batch(self):
        session = Mock()
        session.get.return_value.json.return_value = {"sheets": [{"properties": {"sheetId": 42}}]}
        sheet = sync.PlaylistSheet(session, "workbook")
        sheet.insert_at_top([])
        session.get.assert_not_called()
        session.post.assert_not_called()

        sheet.insert_at_top([["one", "=literal"], ["two", "Second"]])

        self.assertTrue(session.post.call_args.args[0].endswith("/workbook:batchUpdate"))
        insert, *copies, write = session.post.call_args.kwargs["json"]["requests"]
        self.assertEqual(
            [request["copyPaste"]["pasteType"] for request in copies],
            ["PASTE_FORMAT", "PASTE_DATA_VALIDATION", "PASTE_CONDITIONAL_FORMATTING"],
        )
        columns = {"sheetId": 42, "startColumnIndex": 0, "endColumnIndex": len(sync.HEADERS)}
        for request in copies:
            self.assertEqual(
                request["copyPaste"]["source"], {**columns, "startRowIndex": 3, "endRowIndex": 4}
            )
            self.assertEqual(
                request["copyPaste"]["destination"], {**columns, "startRowIndex": 1, "endRowIndex": 3}
            )
        self.assertEqual(write["updateCells"]["fields"], "userEnteredValue")
        self.assertEqual(
            insert["insertDimension"]["range"],
            {"sheetId": 42, "dimension": "ROWS", "startIndex": 1, "endIndex": 3},
        )
        self.assertEqual(write["updateCells"]["start"], {"sheetId": 42, "rowIndex": 1, "columnIndex": 0})
        self.assertEqual(
            write["updateCells"]["rows"][0]["values"][1],
            {"userEnteredValue": {"stringValue": "=literal"}},
        )

    def test_missing_event_is_retried_without_reapproval(self):
        sheet, session = Mock(), Mock()
        row = ["id", "2026.11.01 Event", "url", "", "Public", sync.APPROVED, ""]
        sheet.read.return_value = True, {"id": (2, row)}
        playlists = {"id": [*row[1:3], row[4], ""]}
        sync.process_queue(sheet, session, "key", playlists, lambda: {})
        missing = [sync.WARNING, sync.EVENT_MISSING + "Event"]
        sheet.write.assert_called_once_with(
            [{"range": "'Spotify Playlists'!F2:G2", "values": [missing]}]
        )
        sheet.reset_mock()
        row[5:7] = [sync.WARNING, "Edited explanation"]
        event = {"id": "event-id", "type": "local event", "name": "Event"}
        session.post.return_value.status_code = 409
        session.post.return_value.json.return_value = {"error": {"code": "already_uploaded"}}
        with self.assertLogs(level="INFO") as logs:
            sync.process_queue(sheet, session, "key", playlists, lambda: {"event": [event]})
        self.assertIn("SwingStation reported already_uploaded for url", "\n".join(logs.output))
        self.assertEqual(
            session.post.call_args.kwargs["json"],
            {"spotify_url": "url", "event_id": "event-id", "date": "2026-11-01"},
        )
        sheet.write.assert_called_once_with(
            [{"range": "'Spotify Playlists'!F2:G2", "values": [[sync.DONE, ""]]}]
        )

    def test_error_does_not_retry_even_with_old_missing_event_reason(self):
        sheet, session, events = Mock(), Mock(), Mock()
        row = ["id", "2026.11.01 Event", "url", "", "Public", sync.ERROR, "Event not found: Event"]
        sheet.read.return_value = True, {"id": (2, row)}
        sync.process_queue(sheet, session, "key", {"id": [*row[1:3], row[4], ""]}, events)
        events.assert_not_called()
        session.post.assert_not_called()
        sheet.write.assert_not_called()

    def test_upload_timeout_warns_and_continues_to_the_next_playlist(self):
        sheet, session = Mock(), Mock()
        rows = {
            "first": (2, ["first", "2026.05.15 Event", "url1", "", "Public", sync.APPROVED, ""]),
            "second": (3, ["second", "2026.05.14 Event", "url2", "", "Public", sync.APPROVED, ""]),
        }
        sheet.read.return_value = True, rows
        session.post.side_effect = [sync.requests.exceptions.ReadTimeout(), Mock(status_code=201)]
        event = {"id": "event-id", "type": "local event", "name": "Event"}
        playlists = {playlist_id: [*row[1:3], row[4], ""] for playlist_id, (_, row) in rows.items()}

        sync.process_queue(sheet, session, "key", playlists, lambda: {"event": [event]})

        self.assertEqual(session.post.call_count, 2)
        first, second = [call.args[0][0] for call in sheet.write.call_args_list]
        self.assertEqual(first["range"], "'Spotify Playlists'!F2:G2")
        self.assertEqual(first["values"], [[
            sync.WARNING, "Upload timed out. SwingStation may have received it. Will retry automatically.",
        ]])
        self.assertEqual(second, {"range": "'Spotify Playlists'!F3:G3", "values": [[sync.DONE, ""]]})

    def test_timed_convention_title_publishes_with_normalized_start_time(self):
        sheet, session = Mock(), Mock()
        row = ["id", "2026.03.21 King Swing 2026 (6:00)", "url", "", "Public", sync.APPROVED, ""]
        sheet.read.return_value = True, {"id": (2, row)}
        event = {"id": "convention-id", "type": "convention", "name": "King Swing 2026"}
        session.post.return_value.status_code = 201
        with self.assertLogs(level="INFO") as logs:
            sync.process_queue(
                sheet, session, "key", {"id": [*row[1:3], row[4], "snapshot"]}, lambda: {"king swing 2026": [event]}
            )
        self.assertIn("SwingStation published a new set for url", "\n".join(logs.output))
        self.assertEqual(session.post.call_args.kwargs["json"], {
            "spotify_url": "url", "event_id": "convention-id", "date": "2026-03-21",
            "start_time": "06:00",
        })
        sheet.write.assert_called_once_with(
            [{"range": "'Spotify Playlists'!D2", "values": [["snapshot"]]},
             {"range": "'Spotify Playlists'!F2:G2", "values": [[sync.DONE, ""]]}]
        )

    def test_convention_without_time_needs_action_without_posting(self):
        session = Mock()
        event = {"id": "convention-id", "type": "convention"}
        self.assertEqual(
            sync.publish(session, "key", event, date(2026, 3, 21), "url"),
            (sync.ERROR, "Add a start time to the playlist title, e.g. (23:00)"),
        )
        session.post.assert_not_called()

    def test_title_rejects_invalid_times_and_preserves_event_parentheses(self):
        for title in ("2026.11.01 Event (24:00)", "2026.11.01 Event (6:3)", "2026.11.01 (06:00)"):
            with self.subTest(title=title), self.assertRaises(ValueError):
                sync.parse_title(title)
        self.assertEqual(
            sync.parse_title("2026.11.01 Event (Downtown)"),
            (date(2026, 11, 1), "Event (Downtown)", None),
        )

    def test_only_approved_bad_title_gets_an_error(self):
        sheet, session = Mock(), Mock()
        paused = ["paused", "bad title", "url", "", "Public", sync.PAUSED, ""]
        approved = ["approved", "bad title", "url", "", "Public", sync.APPROVED, ""]
        sheet.read.return_value = True, {"paused": (2, paused), "approved": (3, approved)}
        events = Mock()
        sync.process_queue(
            sheet, session, "key", {"paused": [*paused[1:3], paused[4], ""], "approved": [*approved[1:3], approved[4], ""]}, events
        )
        events.assert_not_called()
        update = sheet.write.call_args.args[0][0]
        self.assertEqual(update["range"], "'Spotify Playlists'!F3:G3")
        self.assertEqual(update["values"][0][0], sync.ERROR)
        self.assertIn("date", update["values"][0][1])
        session.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
