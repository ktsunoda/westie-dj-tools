import unittest
from unittest.mock import Mock

from shared.google_sheets import batch_get_values, batch_update_raw_values


class GoogleSheetsTests(unittest.TestCase):
    def test_batch_get_preserves_range_order_and_empty_ranges(self):
        get = Mock(return_value={"valueRanges": [
            {"values": [["=A2"]]}, {}, {"values": [["last"]]},
        ]})
        ranges = ["Sheet!B2", "Sheet!B3", "Sheet!B4"]

        self.assertEqual(
            batch_get_values(get, ranges, render_option="FORMULA"),
            [[["=A2"]], [], [["last"]]],
        )
        get.assert_called_once_with(
            "/values:batchGet", params={"ranges": ranges, "valueRenderOption": "FORMULA"},
        )

    def test_batch_update_sends_raw_values_and_returns_response(self):
        post = Mock()
        url = "https://sheets.googleapis.com/v4/spreadsheets/workbook"
        updates = [{"range": "Sheet!A1", "values": [["=literal"]]}]

        self.assertIs(batch_update_raw_values(post, url, updates, timeout=60), post.return_value)
        post.assert_called_once_with(
            url + "/values:batchUpdate",
            json={"valueInputOption": "RAW", "data": updates},
            timeout=60,
        )
