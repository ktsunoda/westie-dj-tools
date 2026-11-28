const CONTEST_DUP_REGISTRY = 'Registered Workbooks';
const CONTEST_DUP_STATUS = 'Scan Status';
const CONTEST_DUP_STATUS_HEADERS = [
  'Registry row', 'Workbook ID', 'Status', 'Expires (UTC)', 'Last successful scan (UTC)', 'Error'
];
const CONTEST_DUP_REGISTRY_ID = 'registrySpreadsheetId';
const CONTEST_DUP_HANDLER = 'refreshContestDuplicateChecker';
const CONTEST_DUP_REGISTRY_HEADERS = ['Workbook URL or ID', 'Song ranges (JSON)', 'Extend until (YYYY-MM-DD UTC)'];

function onOpen() {
  SpreadsheetApp.getUi().createMenu('Duplicate Check')
    .addItem('Enable shared timer', 'enableContestDuplicateTimer')
    .addItem('Scan now', CONTEST_DUP_HANDLER)
    .addToUi();
}

function enableContestDuplicateTimer() {
  const workbook = SpreadsheetApp.getActiveSpreadsheet();
  const lock = LockService.getScriptLock();
  lock.waitLock(5000);
  try {
    let registry = workbook.getSheetByName(CONTEST_DUP_REGISTRY);
    if (!registry) {
      registry = workbook.insertSheet(CONTEST_DUP_REGISTRY);
      registry.getRange(1, 1, 1, 3).setValues([CONTEST_DUP_REGISTRY_HEADERS]);
      registry.setFrozenRows(1);
    }
    validateContestDuplicateRegistry(registry);
    registry.getRange('A:C').setNumberFormat('@');
    SpreadsheetApp.flush();

    PropertiesService.getScriptProperties().setProperty(CONTEST_DUP_REGISTRY_ID, workbook.getId());
    const timers = ScriptApp.getProjectTriggers().filter(trigger =>
      trigger.getHandlerFunction() === CONTEST_DUP_HANDLER &&
      trigger.getEventType() === ScriptApp.EventType.CLOCK);
    if (!timers.length) ScriptApp.newTrigger(CONTEST_DUP_HANDLER).timeBased().everyMinutes(1).create();
    timers.slice(1).forEach(trigger => ScriptApp.deleteTrigger(trigger));
  } finally {
    lock.releaseLock();
  }
  workbook.toast('Shared duplicate checker timer enabled.');
}

function validateContestDuplicateRegistry(registry) {
  const headers = registry?.getRange(1, 1, 1, 3).getDisplayValues()[0];
  if (!headers || CONTEST_DUP_REGISTRY_HEADERS.some((header, i) => header !== headers[i])) {
    throw new Error('The Registered Workbooks tab is missing or has unexpected headers.');
  }
}

function contestDuplicateExpiry(now) {
  const year = now.getUTCFullYear();
  const month = now.getUTCMonth() + 2;
  const lastDay = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  return new Date(Date.UTC(year, month, Math.min(now.getUTCDate(), lastDay))).toISOString().slice(0, 10);
}

function contestDuplicateRegistrationDate(value) {
  const date = new Date(value + 'T00:00:00Z');
  return /^\d{4}-\d{2}-\d{2}$/.test(value) &&
    Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

function contestDuplicateWorkbookId(value) {
  const match = value.match(/^https:\/\/docs\.google\.com\/spreadsheets\/d\/([\w-]+)(?:[/?#]|$)/);
  const id = match ? match[1] : value;
  if (!/^[\w-]{20,}$/.test(id)) throw new Error('Invalid Google Sheets URL or workbook ID.');
  return id;
}

function refreshContestDuplicateChecker() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(0)) return;
  try {
    const properties = PropertiesService.getScriptProperties();
    const registryId = properties.getProperty(CONTEST_DUP_REGISTRY_ID);
    if (!registryId) throw new Error('Run Enable shared timer in the registry workbook.');
    const workbook = SpreadsheetApp.openById(registryId);
    const registry = workbook.getSheetByName(CONTEST_DUP_REGISTRY);
    validateContestDuplicateRegistry(registry);
    const count = registry.getLastRow() - 1;
    const rows = count ? registry.getRange(2, 1, count, 3).getDisplayValues() : [];
    const status = getContestScanStatus(workbook);
    const oldCount = status.getLastRow() - 1;
    const previous = oldCount ? status.getRange(2, 1, oldCount, 6).getDisplayValues() : [];
    const {results, failures} = scanContestDuplicateRegistry(rows, registryId, properties, new Date(), previous);
    if (JSON.stringify(results) !== JSON.stringify(previous)) {
      const capacity = status.getMaxRows() - 1;
      if (results.length > capacity) status.insertRowsAfter(capacity + 1, results.length - capacity);
      if (results.length) status.getRange(2, 1, results.length, 6).setValues(results);
      if (oldCount > results.length) {
        status.getRange(results.length + 2, 1, oldCount - results.length, 6).clearContent();
      }
      SpreadsheetApp.flush();
    }
    if (failures) throw new Error(failures + ' registry row(s) failed. See Scan Status and execution logs.');
  } finally {
    lock.releaseLock();
  }
}

function getContestScanStatus(workbook) {
  let sheet = workbook.getSheetByName(CONTEST_DUP_STATUS);
  if (!sheet) {
    sheet = workbook.insertSheet(CONTEST_DUP_STATUS);
    sheet.getRange('A:F').setNumberFormat('@');
    sheet.getRange(1, 1, 1, 6).setValues([CONTEST_DUP_STATUS_HEADERS]);
    sheet.setFrozenRows(1);
    sheet.setColumnWidth(2, 300);
    sheet.setColumnWidths(4, 2, 195);
    sheet.setColumnWidth(6, 420);
  }
  const headers = sheet.getRange(1, 1, 1, 6).getDisplayValues()[0];
  if (CONTEST_DUP_STATUS_HEADERS.some((header, i) => header !== headers[i])) {
    throw new Error('An unrelated tab is named Scan Status. Rename it before scanning.');
  }
  return sheet;
}

function scanContestDuplicateRegistry(rows, registryId, properties, now, previous) {
  const timestamp = now.toISOString();
  const today = timestamp.slice(0, 10);
  const lastSuccess = new Map(previous.filter(row => row[1] && row[4]).map(row => [row[1], row[4]]));
  const seen = new Set();
  const results = [];
  let failures = 0;
  rows.forEach(([url, ranges, extension], index) => {
    if (!url.trim() && !ranges.trim() && !extension.trim()) return;
    const row = String(index + 2);
    let id = '';
    try {
      id = contestDuplicateWorkbookId(url.trim());
      if (id === registryId) throw new Error('The registry cannot scan itself.');
      if (seen.has(id)) throw new Error('Workbook is already registered above.');
      seen.add(id);
      const {expires, expired} = scanRegisteredContestWorkbook(id, ranges, extension.trim(), properties, now, today);
      if (!expired) lastSuccess.set(id, timestamp);
      results.push([row, id, expired ? 'Expired' : 'Active', expires, lastSuccess.get(id) || '', '']);
    } catch (error) {
      failures++;
      const saved = id && properties.getProperty('registration:' + id);
      const expires = saved ? JSON.parse(saved).expires : '';
      console.error('Registry row ' + row + ': ' + error.message);
      results.push([row, id, 'Error', expires, lastSuccess.get(id) || '', 'Error: ' + error.message]);
    }
  });
  return {results, failures};
}

function scanRegisteredContestWorkbook(id, ranges, extension, properties, now, today) {
  const stateKey = 'registration:' + id;
  const state = JSON.parse(properties.getProperty(stateKey) || 'null');
  if (extension && !contestDuplicateRegistrationDate(extension)) {
    throw new Error('Extension must be a valid YYYY-MM-DD date.');
  }
  const baseExpiry = state?.expires || contestDuplicateExpiry(now);
  const expires = extension > baseExpiry ? extension : baseExpiry;
  if (today >= expires) {
    if (!state?.expired) {
      const workbook = SpreadsheetApp.openById(id);
      writeContestDuplicateStatus(getContestDuplicateReview(workbook), expires, true);
      SpreadsheetApp.flush();
      properties.setProperty(stateKey, JSON.stringify({expires, expired: true}));
    }
    return {expires, expired: true};
  }

  const workbook = SpreadsheetApp.openById(id);
  const config = contestDuplicateConfig(workbook, JSON.parse(ranges));
  // Persist the original expiration only after the initial setup succeeds.
  if (state?.expired) properties.deleteProperty('scan:' + id);
  publishContestDuplicates(workbook, properties, config, expires);
  if (!state || state.expires !== expires || state.expired) {
    properties.setProperty(stateKey, JSON.stringify({expires, expired: false}));
  }
  return {expires, expired: false};
}
