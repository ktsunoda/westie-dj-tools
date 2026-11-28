# Contest Duplicate Checker

Flags likely and possible repetitions across configured song ranges in a Google Sheets workbook. The checker uses a one-minute Apps Script timer, with timing subject to Google's trigger scheduling and quotas. Each pass reads the configured ranges in batches. Matching and publishing run only when the input changes or someone selects **Scan now**. Editors can keep working, and edits made during a scan are included on a later pass.

## Install or update a workbook

1. Open the requested workbook with edit access. Identify the tabs and bounded A1 ranges containing song entries. Exclude templates and unrelated content. Include all contest columns and intended rows. Ask if the intended coverage is ambiguous.
2. Open **Extensions → Apps Script**. Copy [Matching.gs](Matching.gs) and [Checker.gs](Checker.gs) into separate script files and save. On update, replace only the existing checker code. Keep other files and manifest settings. If the project already has an `onOpen` handler, omit the checker's `onOpen` wrapper and add `addContestDuplicateCheckerMenu();` to the existing handler once. If the existing checker was installed in a shared script file, update its functions in place to avoid duplicate definitions.
3. Reload the workbook. As the designated installer, select **Duplicate Check → Set up** and approve the Google authorization prompt if required. For agent-assisted setup, let the user complete authorization if prompted, then resume verification. Enter a JSON object mapping tab names to song ranges. For example, `{"Contest Music":["A6:D8","A11:D13"]}` covers just the two sample heat blocks. Use the actual workbook's ranges. Leave the prompt blank to keep saved ranges when available.
4. Check that the **Duplicate Review** tab shows a refreshed timestamp and either results or **No matches**. Open a result link when available and confirm that the source cell is highlighted. In **Apps Script → Triggers**, confirm one time-driven trigger for `refreshContestDuplicateChecker` under the installer's account. Share the review tab link and report the configured ranges. If verification fails, check **Executions** for the error and report any pending action.

Use the same designated installer for reruns. Apps Script lists triggers created by the signed-in account, so a second installer could create a second timer. If the installer changes, have the former installer remove their timer before the new installer runs setup. If the former installer is unavailable, resolve the existing timer before installing another one.

Copying an entire configured workbook carries its code and tab layout. Run **Set up** in the new copy to install its timer and confirm its ranges. The saved ranges are bounded coordinates. Rerun setup to extend coverage or after structural changes that move song cells beyond the configured ranges.

## What gets flagged

- **Likely duplicate** matches normalized artist and title in either order. The checker handles a leading BPM field, case, accents, and common punctuation differences.
- **Possible duplicate** requires one identical field plus a small typo, transposition, or recognized parenthesized version label difference in the other field. Entries need two recognizable fields separated by a spaced hyphen, an en or em dash, or a pipe.
- Both cells are highlighted. The review tab links to song locations. Repeated exact matches link back to the first use so a large group stays readable.

The checker owns the first three columns of its generated **Duplicate Review** tab and its own conditional-format rules. It reports a name collision if an unrelated tab already uses that name. Song text and base formatting are preserved. Results are advisory, especially for remixes and alternate recordings.

## Verify changes

Run `node --test tools/contest-duplicate-checker/checker.test.cjs` from the repository root. For a live pilot, use a workbook copy. Paste a reversed artist/title duplicate into a configured range, confirm both cells are flagged on a scheduled run, and clear the pasted cell. Confirm both flags clear on a later run. Repeat with a bulk paste and a second editor, and verify that rerunning setup under the original installer leaves one timer.
