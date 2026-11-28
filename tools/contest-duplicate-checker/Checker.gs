const CONTEST_DUP_MARKER = 'westie-dj-tools contest duplicate checker';
const CONTEST_DUP_REVIEW = 'Duplicate Review';
const CONTEST_DUP_OUTPUT_VERSION = 2;

function contestDuplicateConfig(workbook, input) {
  if (!input || typeof input !== 'object' || Array.isArray(input) || !Object.keys(input).length) {
    throw new Error('Enter a JSON object mapping tab names to arrays of ranges.');
  }
  return Object.entries(input).map(([name, addresses]) => {
    const sheet = workbook.getSheetByName(name);
    if (!sheet || name === CONTEST_DUP_REVIEW || !Array.isArray(addresses) || !addresses.length) {
      throw new Error('Choose an existing song tab and at least one range: ' + name);
    }
    return {
      sheetId: sheet.getSheetId(),
      addresses: [...new Set(addresses.map(address => {
        if (typeof address !== 'string' || !/^\$?[A-Z]+\$?[1-9]\d*(?::\$?[A-Z]+\$?[1-9]\d*)?$/i.test(address)) {
          throw new Error('Use bounded A1 ranges, such as A6:D13.');
        }
        return sheet.getRange(address).getA1Notation();
      }))]
    };
  });
}

function publishContestDuplicates(workbook, properties, config, expires) {
  const sheets = new Map(workbook.getSheets().map(sheet => [sheet.getSheetId(), sheet]));
  const entries = new Map();
  for (const {sheetId, addresses} of config) {
    const sheet = sheets.get(sheetId);
    if (!sheet || sheet.getName() === CONTEST_DUP_REVIEW) {
      throw new Error('A configured song tab was removed or reserved. Run setup again.');
    }
    for (const address of addresses) {
      const range = sheet.getRange(address);
      const firstRow = range.getRow();
      const firstColumn = range.getColumn();
      range.getDisplayValues().forEach((row, index) => row.forEach((text, offset) => {
        if (!text.trim()) return;
        const cell = contestColumnLabel(firstColumn + offset) + (firstRow + index);
        entries.set(sheetId + ':' + cell, {sheetId, name: sheet.getName(), cell, text});
      }));
    }
  }
  const songs = [...entries.values()];
  const digest = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, JSON.stringify([CONTEST_DUP_OUTPUT_VERSION, expires, config, songs]));
  const hash = Utilities.base64Encode(digest);
  const hashKey = 'scan:' + workbook.getId();
  if (hash === properties.getProperty(hashKey)) return;

  const matches = findContestMatches(songs);
  const review = getContestDuplicateReview(workbook);
  writeContestDuplicateReview(workbook, review, matches);
  writeContestDuplicateStatus(review, expires, false);
  updateContestDuplicateHighlights(sheets, matches);
  SpreadsheetApp.flush();
  properties.setProperty(hashKey, hash);
}

function contestColumnLabel(column) {
  let label = '';
  while (column > 0) {
    column--;
    label = String.fromCharCode(65 + column % 26) + label;
    column = Math.floor(column / 26);
  }
  return label;
}

function getContestDuplicateReview(workbook) {
  const existing = workbook.getSheetByName(CONTEST_DUP_REVIEW);
  if (existing) {
    if (!existing.getDeveloperMetadata().some(metadata => metadata.getKey() === CONTEST_DUP_MARKER)) {
      throw new Error('A tab named Duplicate Review already exists. Rename it before setup.');
    }
    return existing;
  }
  const review = workbook.insertSheet(CONTEST_DUP_REVIEW);
  review.addDeveloperMetadata(CONTEST_DUP_MARKER);
  review.setFrozenRows(2);
  review.setColumnWidth(1, 160);
  review.setColumnWidths(2, 2, 420);
  return review;
}

function writeContestDuplicateStatus(review, expires, expired) {
  review.getRange('D1').setValue(
    (expired ? 'Scanning expired on ' : 'Scanning until ') + expires + ' (UTC)');
}

function writeContestDuplicateReview(workbook, review, matches) {
  const plain = text => SpreadsheetApp.newRichTextValue().setText(text).build();
  const linked = entry => {
    const location = entry.name + '!' + entry.cell;
    const url = workbook.getUrl().split('#')[0] + '#gid=' + entry.sheetId + '&range=' + entry.cell;
    return SpreadsheetApp.newRichTextValue()
      .setText(entry.text + '\n' + location)
      .setLinkUrl(entry.text.length + 1, entry.text.length + 1 + location.length, url)
      .build();
  };
  const rows = [
    [plain('Duplicate Review'), plain('Results refreshed'), plain(new Date().toISOString())],
    [plain('Match'), plain('First use'), plain('Other use')],
    ...matches.map(([first, other, label]) => [plain(label), linked(first), linked(other)])
  ];
  if (!matches.length) rows.push([plain('No matches'), plain(''), plain('')]);
  const oldRows = review.getLastRow();
  const capacity = review.getMaxRows();
  if (rows.length > capacity) review.insertRowsAfter(capacity, rows.length - capacity);
  review.getRange(1, 1, rows.length, 3).setRichTextValues(rows);
  review.getRange(2, 1, 1, 3).setFontWeight('bold');
  review.getRange(3, 1, rows.length - 2, 3).setWrap(true).setVerticalAlignment('top');
  SpreadsheetApp.flush();
  review.autoResizeRows(3, rows.length - 2);
  if (oldRows > rows.length) review.getRange(rows.length + 1, 1, oldRows - rows.length, 3).clearContent();
}

function updateContestDuplicateHighlights(sheets, matches) {
  const flags = new Map();
  for (const [first, second, label] of matches) {
    for (const {sheetId, cell} of [first, second]) {
      if (!flags.has(sheetId)) flags.set(sheetId, new Map());
      const cells = flags.get(sheetId);
      if (!cells.has(cell) || label === 'Likely duplicate') cells.set(cell, label);
    }
  }
  for (const [sheetId, sheet] of sheets) {
    const rules = sheet.getConditionalFormatRules();
    const retained = rules.filter(rule => {
      const condition = rule.getBooleanCondition();
      return !condition || condition.getCriteriaType() !== SpreadsheetApp.BooleanCriteria.CUSTOM_FORMULA ||
        !String(condition.getCriteriaValues()[0]).includes(CONTEST_DUP_MARKER);
    });
    const added = [];
    const cells = [...(flags.get(sheetId) || [])];
    for (const [label, color] of [['Likely duplicate', '#f4b4c0'], ['Possible duplicate', '#ffdf80']]) {
      const addresses = cells.filter(([, flag]) => flag === label).map(([cell]) => cell);
      if (addresses.length) {
        added.push(SpreadsheetApp.newConditionalFormatRule()
          .whenFormulaSatisfied('=N("' + CONTEST_DUP_MARKER + '")=0')
          .setBackground(color).setRanges(sheet.getRangeList(addresses).getRanges()).build());
      }
    }
    if (added.length || retained.length !== rules.length) sheet.setConditionalFormatRules([...added, ...retained]);
  }
}
