const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const context = vm.createContext({});
for (const file of ['Matching.gs', 'Checker.gs', 'Registry.gs']) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, file), 'utf8'), context, {filename: file});
}

function matches(...texts) {
  const entries = texts.map((text, cell) => ({text, cell}));
  return Array.from(context.findContestMatches(entries), ([first, other, label]) =>
    [first.cell, other.cell, label]);
}

test('normalizes BPM, punctuation, accents, and reversed field order', () => {
  assert.deepEqual(matches('100 - À Whisper! - Able Heart', 'able heart — A Whisper'), [
    [0, 1, 'Likely duplicate'],
  ]);
});

test('retains numeric song titles and internal hyphens', () => {
  assert.deepEqual(matches('99 - Jay-Z', 'Jay-Z | 99'), [[0, 1, 'Likely duplicate']]);
});

test('flags remix and typo differences for review', () => {
  assert.deepEqual(matches('SYML - Careful', 'Careful (Paris Unplugged) - SYML', 'SYML - Careufl'), [
    [0, 1, 'Possible duplicate'],
    [0, 2, 'Possible duplicate'],
  ]);
});

test('ignores headers and common titles with different artists', () => {
  assert.deepEqual(matches('Heat 1', 'Stay - Rihanna', 'Stay - Zedd', ''), []);
});

test('links a bulk-pasted repeated group to the first use and clears removed repeats', () => {
  const song = '100 - Whisper - Able Heart';
  assert.equal(matches(...Array(1000).fill(song)).length, 999);
  assert.deepEqual(matches(song), []);
});

test('crossing out a song excludes it from matches until the formatting is removed', () => {
  const song = 'Whisper - Able Heart';
  const fontLines = [['none', 'underline']];
  const range = {
    getRow: () => 6,
    getColumn: () => 2,
    getDisplayValues: () => [[song, song]],
    getFontLines: () => fontLines,
  };
  const sheets = new Map([[1, {
    getName: () => 'Contest Music',
    getRange: () => range,
  }]]);
  const scan = () => context.findContestMatches(
    context.collectContestSongs(sheets, [{sheetId: 1, addresses: ['B6:C6']}])
  );
  assert.equal(scan().length, 1);
  fontLines[0][0] = 'line-through';
  assert.equal(scan().length, 0);
  fontLines[0][0] = 'none';
  assert.equal(scan().length, 1);
});

test('accepts bounded song ranges and rejects unbounded ranges', () => {
  const workbook = {
    getSheetByName: name => name === 'Contest Music' ? {
      getSheetId: () => 740746611,
      getRange: address => ({getA1Notation: () => address}),
    } : null,
  };
  const config = context.contestDuplicateConfig(workbook, {'Contest Music': ['A6:D8', 'A6:D8']});
  assert.deepEqual(JSON.parse(JSON.stringify(config)), [{sheetId: 740746611, addresses: ['A6:D8']}]);
  assert.throws(() => context.contestDuplicateConfig(workbook, {'Contest Music': ['A:D']}), /bounded/);
});

test('clearing matches removes owned rules while keeping unrelated formatting', () => {
  const owned = {
    getBooleanCondition: () => ({
      getCriteriaType: () => 'custom',
      getCriteriaValues: () => ['=N("westie-dj-tools contest duplicate checker")=0'],
    }),
  };
  const unrelated = {getBooleanCondition: () => null};
  const ranges = ['A6', 'B11'];
  let rules = [owned, unrelated];
  context.SpreadsheetApp = {
    BooleanCriteria: {CUSTOM_FORMULA: 'custom'},
    newConditionalFormatRule: () => ({
      whenFormulaSatisfied() { return this; },
      setBackground() { return this; },
      setRanges(cells) { this.cells = cells; return this; },
      build() { assert.deepEqual(Array.from(this.cells), ranges); return owned; },
    }),
  };
  const sheets = new Map([[1, {
    getConditionalFormatRules: () => rules,
    setConditionalFormatRules: value => { rules = Array.from(value); },
    getRangeList: addresses => ({getRanges: () => addresses}),
  }]]);
  const entries = ranges.map(cell => ({sheetId: 1, cell}));
  context.updateContestDuplicateHighlights(sheets, [[...entries, 'Likely duplicate']]);
  assert.deepEqual(rules, [owned, unrelated]);
  context.updateContestDuplicateHighlights(sheets, []);
  assert.deepEqual(rules, [unrelated]);
});

test('expiration uses two UTC calendar months and clamps short months', () => {
  assert.equal(context.contestDuplicateExpiry(new Date('2026-12-31T16:00:00Z')), '2027-02-28');
  assert.equal(context.contestDuplicateExpiry(new Date('2027-12-31T16:00:00Z')), '2028-02-29');
  assert.equal(context.contestDuplicateRegistrationDate('2027-02-29'), false);
});

test('expiration marks the review once and preserves the deadline until explicitly extended', () => {
  const id = 'example-spreadsheet-id';
  const key = 'registration:' + id;
  const saved = new Map();
  const properties = {
    getProperty: name => saved.get(name),
    setProperty: (name, value) => saved.set(name, value),
    deleteProperty: name => saved.delete(name),
  };
  const dates = [];
  const statuses = [];
  let opens = 0;
  context.SpreadsheetApp = {
    openById: () => { opens++; return {}; },
    flush() {},
  };
  context.contestDuplicateConfig = () => [];
  context.publishContestDuplicates = (workbook, props, config, expires) => dates.push(expires);
  context.getContestDuplicateReview = () => ({});
  context.writeContestDuplicateStatus = (review, expires, expired) => statuses.push({expires, expired});
  const scan = (day, extension = '') =>
    context.scanRegisteredContestWorkbook(id, '{}', extension, properties, new Date(day), day);

  scan('2026-11-28');
  scan('2026-12-15');
  assert.deepEqual(dates, ['2027-01-28', '2027-01-28']);
  scan('2027-01-28');
  scan('2027-01-29');
  assert.deepEqual(statuses, [{expires: '2027-01-28', expired: true}]);
  assert.equal(opens, 3);
  assert.deepEqual(JSON.parse(saved.get(key)), {expires: '2027-01-28', expired: true});
  scan('2027-01-30', '2027-02-02');
  assert.equal(dates.at(-1), '2027-02-02');
  assert.deepEqual(JSON.parse(saved.get(key)), {expires: '2027-02-02', expired: false});
});

test('status keeps the last successful scan on failure and expiry and clears recovered errors', () => {
  const first = 'example-spreadsheet-id';
  const second = 'another-spreadsheet-id';
  const earlier = '2027-01-20T03:00:00.000Z';
  const now = new Date('2027-01-21T03:00:00Z');
  const rows = [[first, '{}', ''], [second, '{}', '']];
  const expiry = '2027-01-21';
  const previous = [
    ['2', first, 'Active', expiry, earlier, ''],
    ['3', second, 'Error', expiry, earlier, 'Error: Temporary failure'],
  ];
  const properties = {getProperty: () => JSON.stringify({expires: expiry})};
  context.console = {error() {}};
  context.scanRegisteredContestWorkbook = id => {
    if (id === first) throw new Error('Workbook access denied');
    return {expires: expiry, expired: true};
  };
  const failed = context.scanContestDuplicateRegistry(rows, 'registry', properties, now, previous);
  assert.equal(failed.failures, 1);
  assert.deepEqual(Array.from(failed.results, row => Array.from(row)), [
    ['2', first, 'Error', expiry, earlier, 'Error: Workbook access denied'],
    ['3', second, 'Expired', expiry, earlier, ''],
  ]);
  context.scanRegisteredContestWorkbook = () => ({expires: '2027-02-10', expired: false});
  const recovered = context.scanContestDuplicateRegistry([rows[0]], 'registry', properties, now, failed.results);
  assert.equal(recovered.failures, 0);
  assert.deepEqual(Array.from(recovered.results[0]), ['2', first, 'Active', '2027-02-10', now.toISOString(), '']);
});

test('ignoring one pair preserves other matches and an edited entry invalidates its dismissal', () => {
  const song = 'Whisper - Able Heart';
  const a = {sheetId: 1, cell: 'A6', text: song};
  const b = {sheetId: 1, cell: 'B6', text: song};
  const c = {sheetId: 1, cell: 'C6', text: song};
  const dismissedPair = [a, b, 'Likely duplicate'];
  const anotherPair = [a, c, 'Likely duplicate'];
  const ignored = new Set([context.contestPairKey(dismissedPair)]);

  assert.equal(context.contestPairKey([b, a]), context.contestPairKey(dismissedPair));
  const partition = context.partitionContestPairs([dismissedPair, anotherPair], ignored);
  assert.deepEqual(Array.from(partition.visible), [anotherPair]);
  assert.deepEqual(Array.from(partition.dismissed), [dismissedPair]);
  const edited = [a, {...b, text: '100 - ' + song}, 'Likely duplicate'];
  assert.deepEqual(Array.from(context.partitionContestPairs([edited], ignored).visible), [edited]);
});

test('review selects checked pairs and ignored matches retain only unchecked restores', () => {
  const sheet = {
    getLastRow: () => 6,
    getRange: () => ({
      getNotes: () => [[''], ['b'], [''], ['d']],
      getValues: () => [['Yes', 'a'], ['FALSE', ''], [true, ''], ['No', 'd-new']],
    }),
  };
  assert.deepEqual(Array.from(context.readContestPairDecisions(sheet, true)), ['a']);
  assert.deepEqual(Array.from(context.readContestPairDecisions(sheet, false)), ['b', 'd-new']);
});

test('the scan formula switches cities in the workbook using one scan instant', () => {
  const instant = '2027-01-20T03:00:00.000Z';
  const calls = [];
  context.Utilities = {formatDate(time, zone) {
    calls.push(zone);
    assert.equal(time.toISOString(), instant);
    return zone;
  }};
  const formula = context.contestScanTimeFormula(new Date(instant), 1234);
  assert.equal(formula, '="Last Scan (1.23s): "&SWITCH(C1,"San Francisco, United States","America/Los_Angeles",' +
    '"Austin, United States","America/Chicago","Atlanta, United States","America/New_York",' +
    '"London, United Kingdom","Europe/London","Frankfurt, Germany","Europe/Berlin",' +
    '"Tokyo, Japan","Asia/Tokyo","Select a city")');
  assert.equal(calls.length, 6);
});

test('review tabs move to the end in order and preserve the active tab', () => {
  let active;
  const names = ['Contest Music', 'Ignored Dups', 'Review Dups', 'Template'];
  const tabs = names.map(name => ({name, getIndex: () => names.indexOf(name) + 1}));
  active = tabs[0];
  const workbook = {
    getNumSheets: () => names.length,
    getActiveSheet: () => active,
    setActiveSheet: sheet => { active = sheet; },
    moveActiveSheet(index) {
      names.splice(names.indexOf(active.name), 1);
      names.splice(index - 1, 0, active.name);
    },
  };
  context.orderContestDuplicateTabs(workbook, tabs[2], tabs[1]);
  assert.deepEqual(names, ['Contest Music', 'Template', 'Review Dups', 'Ignored Dups']);
  assert.equal(active, tabs[0]);
});

test('ignored pair decisions can be read directly below the first-row header', () => {
  const sheet = {
    getLastRow: () => 2,
    getRange(row, column, count, width) {
      assert.deepEqual([row, column, count, width], [2, 4, 1, 2]);
      return {getValues: () => [[false, 'ignored-pair']]};
    },
  };
  assert.deepEqual(Array.from(context.readContestPairDecisions(sheet, false, 2)), ['ignored-pair']);
});

test('a first scan creates both review tabs with their final layout and empty states', () => {
  const isolated = vm.createContext({});
  for (const file of ['Matching.gs', 'Checker.gs']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, file), 'utf8'), isolated, {filename: file});
  }
  const tabs = new Map([['Contest Music', {getSheetId: () => 1, getConditionalFormatRules: () => []}]]);
  const grid = new Map();
  const frozen = new Map();
  const stored = new Map();
  const builder = (value = '') => ({
    setText: text => builder(text),
    build: () => value,
    requireValueInList: () => builder(),
    setAllowInvalid: () => builder(),
    setHelpText: () => builder(),
  });
  isolated.SpreadsheetApp = {
    newRichTextValue: () => builder(),
    newDataValidation: () => builder(),
    flush() {},
  };
  isolated.Utilities = {
    DigestAlgorithm: {SHA_256: 'sha256'},
    computeDigest: () => 'new-hash',
    base64Encode: value => value,
    formatDate: () => 'scan time',
  };

  const workbook = {
    getId: () => 'new-workbook',
    getSheets: () => [...tabs.values()],
    getSheetByName: name => tabs.get(name),
    getNumSheets: () => tabs.size,
    insertSheet(name) {
      const cells = new Map();
      grid.set(name, cells);
      const tab = {
        getIndex: () => [...tabs.keys()].indexOf(name) + 1,
        getLastRow: () => 0,
        getMaxRows: () => 100,
        addDeveloperMetadata() {},
        setColumnWidth() {},
        setColumnWidths() {},
        setFrozenRows: count => frozen.set(name, count),
        hideColumns() {},
        autoResizeRows() {},
        getRange(address, column) {
          const key = typeof address === 'string' ? address : address + ':' + column;
          const range = {
            getDisplayValue: () => cells.get(key) || '',
            getDisplayValues: () => [['', '']],
            setRichTextValues: value => { cells.set(key, value); return range; },
            setValue: value => { cells.set(key, value); return range; },
            setFormula: value => { cells.set(key, value); return range; },
            setFontWeight: () => range,
            setWrap: () => range,
            setVerticalAlignment: () => range,
            clearContent: () => range,
            clearNote: () => range,
            clearDataValidations: () => range,
            setDataValidation: () => range,
          };
          return range;
        },
      };
      tabs.set(name, tab);
      return tab;
    },
  };
  const properties = {
    getProperty: key => stored.get(key),
    setProperty: (key, value) => stored.set(key, value),
  };

  isolated.publishContestDuplicates(workbook, properties, [], '2027-01-28');
  assert.deepEqual([...tabs.keys()], ['Contest Music', 'Review Dups', 'Ignored Dups']);
  assert.deepEqual([...frozen.entries()], [['Review Dups', 2], ['Ignored Dups', 1]]);
  const review = grid.get('Review Dups');
  const ignored = grid.get('Ignored Dups');
  assert.equal(review.get('A1'), '🟢 Active');
  assert.match(review.get('B1'), /^="Last Scan \(\d+\.\d{2}s\): "/);
  assert.equal(review.get('C1'), 'Frankfurt, Germany');
  assert.equal(review.get('2:4'), 'Ignore');
  assert.equal(review.get('2:1')[1][0], 'No matches');
  assert.equal(ignored.get('1:1')[0][0], 'Match');
  assert.equal(ignored.get('1:1')[1][0], 'No ignored matches');
  assert.equal(ignored.get('1:4'), 'Unignore');
});

test('recognizes the Africa cover through its base title and a whole shared artist', () => {
  const first = '89 - Africa (Piano Acoustic Cover) - Toto, Tyler Ward & Lisa Cimorelli';
  const second = 'africa - toto';
  assert.deepEqual(matches(first, second), [[0, 1, 'Possible duplicate']]);
  const pairs = context.findContestMatches([{text: first}, {text: second}]);
  assert.equal(pairs[0].length, 3);
});

test('requires a shared complete artist and allows parenthetical variants', () => {
  assert.deepEqual(matches('Toto & Tyler Ward - Africa [Radio Edit]', 'Africa - Lisa Cimorelli & Tyler Ward'), [
    [0, 1, 'Possible duplicate'],
  ]);
  assert.deepEqual(matches('Africa - Totoro & Tyler Ward', 'Africa - Toto'), []);
  assert.deepEqual(matches('Sweet Dreams (Are Made of This) - Eurythmics', 'Sweet Dreams - Eurythmics'), [[0, 1, 'Possible duplicate']]);
  assert.deepEqual(matches('Africa - Toto & Tyler Ward', 'Rosanna - Toto'), []);
});

test('matches one-sided hyphens and the original bare-hyphen Stripped variant', () => {
  const stripped = '99 - Never Be Without Love (Stripped) - Billy Raffoul  ';
  for (const entry of [
    'Billy Raffoul- Never Be Without Love',
    'Billy Raffoul -Never Be Without Love',
    'Billy Raffoul-Never Be Without Love',
  ]) {
    assert.deepEqual(matches(entry, stripped), [[0, 1, 'Possible duplicate']]);
  }
  assert.deepEqual(matches('99 - Test -Jay-Z', 'Jay-Z - Test'), [[0, 1, 'Likely duplicate']]);
  assert.deepEqual(matches('Billy Raffoul-Never Be Without Love'), []);
});

test('ignores arbitrary balanced annotations for possible matches, including embedded separators', () => {
  assert.deepEqual(matches('Africa (Intro [Tape - A]) - Toto', 'Toto - Africa [Bonus]'), [
    [0, 1, 'Possible duplicate'],
  ]);
  assert.deepEqual(matches('Africa (Intro [Tape - A]) - Toto', 'Toto - Africa (Intro [Tape - A])'), [
    [0, 1, 'Likely duplicate'],
  ]);
  assert.deepEqual(matches('Africa (Intro) - Toto', 'Africa [Bonus] - Tyler Ward'), []);
});

test('checkbox refresh preserves valid rules and pending clicks for unchanged pairs', () => {
  const rule = {getCriteriaType: () => 'checkbox', getCriteriaValues: () => ['Yes', 'No']};
  context.SpreadsheetApp.DataValidationCriteria = {CHECKBOX: 'checkbox'};
  const operations = [];
  const sheet = {
    getRange(row, column, count, width) {
      return {
        getValues: () => [['Yes', 'same'], ['Yes', 'old'], ['', ''], ['', '']],
        getDataValidations: () => [[rule], [rule], [null], [null]],
        insertCheckboxes: (...values) => operations.push(['insert', row, count, ...values]),
        setValues: values => operations.push(['keys', ...Array.from(values, ([key]) => key)]),
        clearDataValidations() { operations.push(['clear rule', row]); return this; },
        clearNote() {},
        clearContent: () => operations.push(['clear content', row, width]),
      };
    },
    getRangeList: addresses => ({
      setValue: value => operations.push(['reset', ...addresses, value]),
    }),
  };
  context.updateContestPairCheckboxes(sheet, 2, 6, ['same', 'new', 'third', 'fourth']);
  assert.deepEqual(operations, [
    ['insert', 4, 2, 'Yes', 'No'],
    ['reset', 'D3', 'No'],
    ['keys', 'same', 'new', 'third', 'fourth'],
    ['clear rule', 6],
    ['clear content', 6, 2],
  ]);
});
