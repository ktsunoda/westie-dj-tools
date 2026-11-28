const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const context = vm.createContext({});
for (const file of ['Matching.gs', 'Checker.gs']) {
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
