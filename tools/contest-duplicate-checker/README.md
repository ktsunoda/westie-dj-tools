# Contest Duplicate Checker

One Google-hosted Apps Script project scans the song ranges registered in a private control workbook. Each contest workbook gets its own **Review Dups** tab and source-cell highlights. The first scan creates **Review Dups** and **Ignored Dups** as the final two tabs, in that order. **Ignored Dups** starts with the column headings in row 1. Existing checker tabs are renamed in place. The timer scans about once a minute, subject to Google's scheduling and runtime limits.

## Set up the shared project once

1. Create a private Google Sheets workbook named **Contest Duplicate Checker Registry**. Keep edit access limited to trusted operators. Anyone who can edit registrations could direct the timer to workbooks the timer owner can edit.
2. In that workbook, open **Extensions → Apps Script**, name the project **Contest Duplicate Checker**, and save [Matching.gs](Matching.gs), [Checker.gs](Checker.gs), and [Registry.gs](Registry.gs) as separate script files. Reload the registry workbook.
3. Using the Google account with Editor access to the contest workbooks, run **Duplicate Check → Enable shared timer** and complete Google authorization. The project needs spreadsheet access across files and authorization to create its timer.
4. Verify that **Registered Workbooks** exists and **Apps Script → Triggers** shows one time-driven `refreshContestDuplicateChecker` trigger. Use that same account when managing the timer.

## Register a contest workbook

1. Open the target workbook and find the bounded song ranges across its contest columns. Exclude template and restricted tabs unless explicitly requested. Include room for planned pastes.
2. Add or update its row on **Registered Workbooks**. Put the workbook URL in column A and the tab-to-range JSON in column B, for example `{"Contest Music":["A6:O100"]}`. Leave column C blank for the default expiration. Find existing rows by spreadsheet ID, which is the same across tab URLs. Use one row per workbook.
3. Run **Duplicate Check → Scan now** in the registry or wait for the shared timer. Check the contest workbook's **Review Dups** tab for matches, the last scan time, and the active or disabled status. Check a source highlight when a match exists. Use **Apps Script → Executions** in the registry to verify a scheduled run or investigate errors. Share the review tab link and covered ranges.

An existing workbook-bound checker must have its old timer stopped before registering the workbook here. If it never completed authorization and setup, it has no timer to stop. The shared checker can use an existing review tab created by the older checker.

## Review and dismiss matches

**Review Dups** starts with **🟢 Active** or **🔴 Disabled**, followed by **Last Scan**, with the scan duration in seconds in parentheses and the completion time beside it. In the adjacent city dropdown, choose San Francisco, Austin, Atlanta, London, Frankfurt, or Tokyo by city and country to convert the last scan time immediately. The time follows each city's daylight saving rules. Frankfurt is the default. The effective expiration date is in **Scan Status** in the registry.

Check **Ignore** to move a match to **Ignored Dups** on the next scan. Check **Unignore** there to bring it back. Highlights remain on source cells that still have another visible match. A dismissal applies to the two source cells and their current text. Changing either entry invalidates it.

## Track scans in the registry

**Scan Status** is maintained by the checker. It shows the registration row, workbook ID, active or expired state, effective expiration, last successful scan, and the current error if a scan failed. The timestamp updates even when a scan finds unchanged song entries. Failed and expired registrations retain their last success timestamp. After fixing a registration, use **Duplicate Check → Scan now** to refresh its status. Execution logs are available in Apps Script for failures affecting the registry itself.

## Expiration

Scanning expires at midnight UTC on the date two calendar months after the first successful scan. Dates that exceed the target month's length use that month's last day. Updating the registration or resaving code preserves the expiry.

To extend coverage, enter a later date in column C as plain text in `YYYY-MM-DD` format. To resume expired coverage, enter a date after today. An extension persists after a successful scan. Expired workbooks keep their results and highlights, and the review tab shows that scanning expired. The timer skips their song ranges.

## Release a code update

Save the updated files in the **registry workbook's Apps Script project**. The existing timer uses the project's saved code on its next run. Bump `CONTEST_DUP_OUTPUT_VERSION` in `Checker.gs` when matching or review output changes so unchanged song grids are republished. Verify the next scheduled run before calling the release complete.

## Matching and tests

The checker compares normalized artist and title in either order. It handles leading BPM, case, accents, and common punctuation. It flags close typos and differences in parenthetical or bracketed text when the other field matches. A shared complete artist name and the same base title also produce a possible match. The base comparison removes text inside parentheses or square brackets without a vocabulary list. Entries may use a hyphen with a space on either side, an en or em dash, or a pipe. A single unspaced hyphen can be used as a fallback when the parsed fields match another entry.

Run `node --test tools/contest-duplicate-checker/checker.test.cjs`. For a live pilot, use a contest workbook copy. Add and clear a reversed duplicate, try a bulk paste and simultaneous edits, and verify one timer and a successful time-driven scan.
