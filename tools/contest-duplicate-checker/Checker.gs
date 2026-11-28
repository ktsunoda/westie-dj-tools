/** @OnlyCurrentDoc */

const CONTEST_DUP_CONFIG = 'contestDuplicateChecker.config';
const CONTEST_DUP_HASH = 'contestDuplicateChecker.hash';
const CONTEST_DUP_MARKER = 'westie-dj-tools contest duplicate checker';
const CONTEST_DUP_REVIEW = 'Duplicate Review';
const CONTEST_DUP_HANDLER = 'refreshContestDuplicateChecker';

function onOpen() {
  addContestDuplicateCheckerMenu();
}

function addContestDuplicateCheckerMenu() {
  SpreadsheetApp.getUi().createMenu('Duplicate Check')
    .addItem('Set up', 'setupContestDuplicateChecker')
    .addItem('Scan now', 'scanContestDuplicateCheckerNow')
    .addToUi();
}

function setupContestDuplicateChecker() {
  const workbook = SpreadsheetApp.getActiveSpreadsheet();
  const properties = PropertiesService.getDocumentProperties();
  const current = JSON.parse(properties.getProperty(CONTEST_DUP_CONFIG) || 'null');
  const ui = SpreadsheetApp.getUi();
  const answer = ui.prompt('Set up duplicate checking',
    'Enter tabs and bounded song ranges as JSON, for example {"Contest Music":["A6:D13"]}.' +
    (current ? '\nLeave blank to reuse the saved ranges.' : ''), ui.ButtonSet.OK_CANCEL);
  if (answer.getSelectedButton() !== ui.Button.OK) return;
  const input = answer.getResponseText().trim();
  const config = input ? contestDuplicateConfig(workbook, JSON.parse(input)) : current;
  if (!config) throw new Error('Enter at least one song range.');
  withContestDuplicateLock(() => {
    // Persist the new configuration only after its initial scan succeeds.
    properties.deleteProperty(CONTEST_DUP_HASH);
    publishContestDuplicates(workbook, properties, config);
    properties.setProperty(CONTEST_DUP_CONFIG, JSON.stringify(config));
    const timers = ScriptApp.getProjectTriggers()
      .filter(trigger => trigger.getHandlerFunction() === CONTEST_DUP_HANDLER &&
        trigger.getEventType() === ScriptApp.EventType.CLOCK);
    if (!timers.length) ScriptApp.newTrigger(CONTEST_DUP_HANDLER).timeBased().everyMinutes(1).create();
    timers.slice(1).forEach(trigger => ScriptApp.deleteTrigger(trigger));
  }, true);
  workbook.toast('Duplicate checking is enabled.');
}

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

function scanContestDuplicateCheckerNow() {
  withContestDuplicateLock(() => runContestDuplicateChecker(true), true);
  SpreadsheetApp.getActiveSpreadsheet().toast('Duplicate scan complete.');
}

function refreshContestDuplicateChecker() {
  withContestDuplicateLock(() => runContestDuplicateChecker(false), false);
}

function withContestDuplicateLock(work, interactive) {
  const lock = LockService.getDocumentLock();
  if (!lock.tryLock(interactive ? 5000 : 0)) {
    if (interactive) throw new Error('A duplicate scan is already running. Try again shortly.');
    return;
  }
  try {
    work();
    SpreadsheetApp.flush();
  } finally {
    lock.releaseLock();
  }
}

function runContestDuplicateChecker(force) {
  const properties = PropertiesService.getDocumentProperties();
  const config = JSON.parse(properties.getProperty(CONTEST_DUP_CONFIG) || 'null');
  if (!config) {
    if (force) throw new Error('Run Duplicate Check → Set up first.');
    return;
  }
  if (force) properties.deleteProperty(CONTEST_DUP_HASH);
  publishContestDuplicates(SpreadsheetApp.getActiveSpreadsheet(), properties, config);
}

function publishContestDuplicates(workbook, properties, config) {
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
  const digest = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, JSON.stringify([config, songs]));
  const hash = Utilities.base64Encode(digest);
  if (hash === properties.getProperty(CONTEST_DUP_HASH)) return;

  const matches = findContestMatches(songs);
  const review = getContestDuplicateReview(workbook);
  writeContestDuplicateReview(workbook, review, matches);
  updateContestDuplicateHighlights(sheets, matches);
  SpreadsheetApp.flush();
  properties.setProperty(CONTEST_DUP_HASH, hash);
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

function writeContestDuplicateReview(workbook, review, matches) {
  const plain = text => SpreadsheetApp.newRichTextValue().setText(text).build();
  const linked = entry => SpreadsheetApp.newRichTextValue()
    .setText(entry.name + '!' + entry.cell + ' — ' + entry.text)
    .setLinkUrl(workbook.getUrl().split('#')[0] + '#gid=' + entry.sheetId + '&range=' + entry.cell)
    .build();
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
