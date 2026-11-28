const CONTEST_DUP_MARKER = 'westie-dj-tools contest duplicate checker';
const CONTEST_DUP_REVIEW = 'Review Dups';
const CONTEST_DUP_IGNORED = 'Ignored Dups';
const CONTEST_DUP_LEGACY_TABS = {
  [CONTEST_DUP_REVIEW]: 'Duplicate Review',
  [CONTEST_DUP_IGNORED]: 'Ignored Matches'
};
const CONTEST_DUP_OUTPUT_VERSION = 13;
const CONTEST_DUP_TIMEZONES = {
  'San Francisco, United States': 'America/Los_Angeles',
  'Austin, United States': 'America/Chicago',
  'Atlanta, United States': 'America/New_York',
  'London, United Kingdom': 'Europe/London',
  'Frankfurt, Germany': 'Europe/Berlin',
  'Tokyo, Japan': 'Asia/Tokyo'
};

function contestDuplicateConfig(workbook, input) {
  if (!input || typeof input !== 'object' || Array.isArray(input) || !Object.keys(input).length) {
    throw new Error('Enter a JSON object mapping tab names to arrays of ranges.');
  }
  return Object.entries(input).map(([name, addresses]) => {
    const sheet = workbook.getSheetByName(name);
    if (!sheet || [CONTEST_DUP_REVIEW, CONTEST_DUP_IGNORED].includes(name) || !Array.isArray(addresses) || !addresses.length) {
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

function collectContestSongs(sheets, config) {
  const entries = new Map();
  for (const {sheetId, addresses} of config) {
    const sheet = sheets.get(sheetId);
    if (!sheet || [CONTEST_DUP_REVIEW, CONTEST_DUP_IGNORED].includes(sheet.getName())) {
      throw new Error('A configured song tab was removed or reserved. Run setup again.');
    }
    for (const address of addresses) {
      const range = sheet.getRange(address);
      const firstRow = range.getRow();
      const firstColumn = range.getColumn();
      const fontLines = range.getFontLines();
      range.getDisplayValues().forEach((row, index) => row.forEach((text, offset) => {
        if (!text.trim() || fontLines[index][offset] === 'line-through') return;
        const cell = contestColumnLabel(firstColumn + offset) + (firstRow + index);
        entries.set(sheetId + ':' + cell, {sheetId, name: sheet.getName(), cell, text});
      }));
    }
  }
  return [...entries.values()];
}

function publishContestDuplicates(workbook, properties, config, expires) {
  const startedAt = Date.now();
  const sheets = new Map(workbook.getSheets().map(sheet => [sheet.getSheetId(), sheet]));
  const songs = collectContestSongs(sheets, config);
  const review = getContestDuplicateReview(workbook);
  const ignored = getContestDuplicateReview(workbook, CONTEST_DUP_IGNORED);
  const ignoredDataRow = ignored.getRange('A1').getDisplayValue() === 'Match' ? 2 : 3;
  const ignoredKeys = new Set(readContestPairDecisions(ignored, false, ignoredDataRow));
  for (const key of readContestPairDecisions(review, true)) ignoredKeys.add(key);

  const hashKey = 'scan:' + workbook.getId();
  const getHash = keys => Utilities.base64Encode(Utilities.computeDigest(
    Utilities.DigestAlgorithm.SHA_256,
    JSON.stringify([CONTEST_DUP_OUTPUT_VERSION, expires, config, songs, [...keys].sort()])
  ));
  const previousHash = properties.getProperty(hashKey);
  let hash = getHash(ignoredKeys);
  const rebuilt = hash !== previousHash;
  if (rebuilt) {
    const matches = findContestMatches(songs);
    const {visible, dismissed} = partitionContestPairs(matches, ignoredKeys);
    writeContestDuplicateReview(workbook, ignored, dismissed, true);
    writeContestDuplicateReview(workbook, review, visible, false);
    updateContestDuplicateHighlights(sheets, visible);
    orderContestDuplicateTabs(workbook, review, ignored);
    hash = getHash(dismissed.map(contestPairKey));
  }

  const finishedAt = new Date();
  writeContestScanTimes(review, finishedAt, finishedAt.getTime() - startedAt);
  writeContestDuplicateStatus(review, expires, false);
  SpreadsheetApp.flush();
  if (hash !== previousHash) properties.setProperty(hashKey, hash);
}

function contestPairKey([first, second]) {
  const identity = entry => JSON.stringify([entry.sheetId, entry.cell, entry.text]);
  return JSON.stringify([identity(first), identity(second)].sort());
}

function partitionContestPairs(matches, ignoredKeys) {
  const visible = [];
  const dismissed = [];
  for (const match of matches) {
    (ignoredKeys.has(contestPairKey(match)) ? dismissed : visible).push(match);
  }
  return {visible, dismissed};
}

function readContestPairDecisions(sheet, checked, firstRow = 3) {
  const count = sheet.getLastRow() - firstRow + 1;
  if (count <= 0) return [];
  const rows = sheet.getRange(firstRow, 4, count, 2).getValues();
  const legacyNotes = rows.some(([value, key]) => !key && (typeof value === 'boolean' ||
    value === 'TRUE' || value === 'FALSE')) ? sheet.getRange(firstRow, 4, count).getNotes() : [];
  return rows.flatMap(([value, key], index) => {
    const legacyKey = legacyNotes[index]?.[0];
    const decision = [true, 'TRUE', 'Yes'].includes(value) ? true
      : [false, 'FALSE', 'No'].includes(value) ? false : null;
    return decision === checked && (key || legacyKey) ? [key || legacyKey] : [];
  });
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

function getContestDuplicateReview(workbook, name = CONTEST_DUP_REVIEW) {
  const current = workbook.getSheetByName(name);
  const existing = current || workbook.getSheetByName(CONTEST_DUP_LEGACY_TABS[name]);
  if (existing) {
    if (!existing.getDeveloperMetadata().some(metadata => metadata.getKey() === CONTEST_DUP_MARKER)) {
      if (current) throw new Error('A tab named ' + name + ' already exists. Rename it before setup.');
    } else {
      if (!current) existing.setName(name);
      return existing;
    }
  }
  const review = workbook.insertSheet(name);
  review.addDeveloperMetadata(CONTEST_DUP_MARKER);
  review.setFrozenRows(name === CONTEST_DUP_IGNORED ? 1 : 2);
  review.setColumnWidth(1, 160);
  review.setColumnWidths(2, 2, 420);
  return review;
}

function orderContestDuplicateTabs(workbook, review, ignored) {
  const last = workbook.getNumSheets();
  if (review.getIndex() === last - 1 && ignored.getIndex() === last) return;
  const active = workbook.getActiveSheet();
  try {
    workbook.setActiveSheet(ignored);
    workbook.moveActiveSheet(last);
    if (review.getIndex() !== last - 1) {
      workbook.setActiveSheet(review);
      workbook.moveActiveSheet(last - 1);
    }
  } finally {
    workbook.setActiveSheet(active);
  }
}

function writeContestDuplicateStatus(review, expires, expired) {
  review.getRange('A1').setValue(expired ? '🔴 Disabled' : '🟢 Active').setFontWeight('bold');
}

function contestScanTimeFormula(now, elapsedMs) {
  const duration = (elapsedMs / 1000).toFixed(2) + 's';
  const options = Object.entries(CONTEST_DUP_TIMEZONES).flatMap(([city, timezone]) => [
    '"' + city + '"', '"' + Utilities.formatDate(now, timezone, 'yyyy-MM-dd HH:mm:ss z') + '"'
  ]);
  return '="Last Scan (' + duration + '): "&SWITCH(C1,' + options.join(',') + ',"Select a city")';
}

function writeContestScanTimes(review, now, elapsedMs) {
  const selector = review.getRange('C1');
  const cities = Object.keys(CONTEST_DUP_TIMEZONES);
  if (!cities.includes(selector.getDisplayValue())) {
    const oldSelector = review.getRange('D1:E1');
    const legacy = {SF: 'San Francisco', Berlin: 'Frankfurt', Chicago: 'Austin', 'New York': 'Atlanta'};
    const migrated = oldSelector.getDisplayValues()[0].map(value =>
      cities.find(city => city === value || city.startsWith((legacy[value] || value) + ',')));
    selector.clearNote().setDataValidation(SpreadsheetApp.newDataValidation()
      .requireValueInList(cities, true).setAllowInvalid(false)
      .setHelpText('Timezone for the last successful scan').build())
      .setValue(migrated.find(Boolean) || 'Frankfurt, Germany');
    oldSelector.clearContent().clearDataValidations();
  }
  review.getRange('B1').setFormula(contestScanTimeFormula(now, elapsedMs));
}

function writeContestDuplicateReview(workbook, review, matches, ignored) {
  const plain = text => SpreadsheetApp.newRichTextValue().setText(text).build();
  const linked = entry => SpreadsheetApp.newRichTextValue()
    .setText(entry.cell + ': ' + entry.text)
    .setLinkUrl(workbook.getUrl().split('#')[0] + '#gid=' + entry.sheetId + '&range=' + entry.cell)
    .build();
  const rows = [
    [plain('Match'), plain('First use'), plain('Other use')],
    ...matches.map(([first, other, label]) => [plain(label), linked(first), linked(other)])
  ];
  if (!matches.length) rows.push([plain(ignored ? 'No ignored matches' : 'No matches'), plain(''), plain('')]);
  const headerRow = ignored ? 1 : 2;
  const firstMatchRow = headerRow + 1;
  const lastRow = headerRow + rows.length - 1;
  const oldRows = review.getLastRow();
  const capacity = review.getMaxRows();
  if (lastRow > capacity) review.insertRowsAfter(capacity, lastRow - capacity);
  review.getRange(headerRow, 1, rows.length, 3).setRichTextValues(rows);
  review.getRange(headerRow, 4).setValue(ignored ? 'Unignore' : 'Ignore');
  review.getRange(headerRow, 1, 1, 4).setFontWeight('bold');
  review.setFrozenRows(headerRow);
  review.setColumnWidth(4, 80);
  review.hideColumns(5);
  updateContestPairCheckboxes(review, firstMatchRow, oldRows, matches.map(contestPairKey));
  review.getRange(firstMatchRow, 1, rows.length - 1, 3)
    .setFontWeight('normal').setWrap(true).setVerticalAlignment('top');
  SpreadsheetApp.flush();
  review.autoResizeRows(firstMatchRow, rows.length - 1);
  if (oldRows > lastRow) {
    review.getRange(lastRow + 1, 1, oldRows - lastRow, 3).clearContent();
  }
}

function updateContestPairCheckboxes(sheet, firstRow, oldLastRow, keys) {
  if (keys.length) {
    const rows = sheet.getRange(firstRow, 4, keys.length, 2).getValues();
    const rules = sheet.getRange(firstRow, 4, keys.length).getDataValidations();
    const insert = [];
    const reset = [];
    keys.forEach((key, index) => {
      const [value, previousKey] = rows[index];
      const [rule] = rules[index];
      const valid = rule?.getCriteriaType() === SpreadsheetApp.DataValidationCriteria.CHECKBOX &&
        JSON.stringify(rule.getCriteriaValues()) === JSON.stringify(['Yes', 'No']);
      const row = firstRow + index;
      if (!valid) {
        const last = insert[insert.length - 1];
        if (last && last[1] === row - 1) last[1] = row;
        else insert.push([row, row]);
      } else if (previousKey !== key || (value !== 'Yes' && value !== 'No')) {
        reset.push('D' + row);
      }
    });
    for (const [start, end] of insert) {
      sheet.getRange(start, 4, end - start + 1).insertCheckboxes('Yes', 'No');
    }
    if (reset.length) sheet.getRangeList(reset).setValue('No');
    if (keys.some((key, index) => key !== rows[index][1])) {
      sheet.getRange(firstRow, 5, keys.length).setValues(keys.map(key => [key]));
    }
  }
  const firstUnused = firstRow + keys.length;
  if (oldLastRow >= firstUnused) {
    const count = oldLastRow - firstUnused + 1;
    sheet.getRange(firstUnused, 4, count).clearDataValidations().clearNote();
    sheet.getRange(firstUnused, 4, count, 2).clearContent();
  }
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
