const CONTEST_DUP_REGISTRY = 'Registered Workbooks';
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
    const registry = SpreadsheetApp.openById(registryId).getSheetByName(CONTEST_DUP_REGISTRY);
    validateContestDuplicateRegistry(registry);
    const count = registry.getLastRow() - 1;
    if (!count) return;
    scanContestDuplicateRegistry(registry.getRange(2, 1, count, 3).getDisplayValues(),
      registryId, properties, new Date());
  } finally {
    lock.releaseLock();
  }
}

function scanContestDuplicateRegistry(rows, registryId, properties, now) {
  const today = now.toISOString().slice(0, 10);
  const seen = new Set();
  let failures = 0;
  rows.forEach(([url, ranges, extension], index) => {
    if (!url.trim() && !ranges.trim() && !extension.trim()) return;
    try {
      const workbookId = contestDuplicateWorkbookId(url.trim());
      if (workbookId === registryId) throw new Error('The registry cannot scan itself.');
      if (seen.has(workbookId)) throw new Error('Workbook is already registered above.');
      seen.add(workbookId);
      scanRegisteredContestWorkbook(workbookId, ranges, extension.trim(), properties, now, today);
    } catch (error) {
      failures++;
      console.error('Registry row ' + (index + 2) + ': ' + error.message);
    }
  });
  if (failures) throw new Error(failures + ' registry row(s) failed. See execution logs.');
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
    return;
  }

  const workbook = SpreadsheetApp.openById(id);
  const config = contestDuplicateConfig(workbook, JSON.parse(ranges));
  // Persist the original expiration only after the initial setup succeeds.
  if (state?.expired) properties.deleteProperty('scan:' + id);
  publishContestDuplicates(workbook, properties, config, expires);
  if (!state || state.expires !== expires || state.expired) {
    properties.setProperty(stateKey, JSON.stringify({expires, expired: false}));
  }
}
