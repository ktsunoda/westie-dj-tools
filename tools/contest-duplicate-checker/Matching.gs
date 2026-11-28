// The same code runs in Apps Script and the offline Node test harness.
function normalizeContestPart(value) {
  return value.normalize('NFKD').toLowerCase().replace(/\p{M}/gu, '')
    .replace(/['’]/g, '').replace(/&/g, ' and ')
    .replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
}

function parseContestSong(text) {
  const split = value => value.split(/\s+[-–—|]\s+|\s*[–—|]\s*/);
  const withoutTempo = text.trim().replace(/^\d{2,3}(?:\.\d+)?\s*(?:bpm\s*)?[-–—:|]\s*/i, '');
  const stripped = split(withoutTempo);
  const parts = stripped.length === 2 ? stripped : split(text.trim());
  if (parts.length !== 2) return null;
  const fields = parts.map(normalizeContestPart);
  if (fields.some(field => !field)) return null;
  const baseFields = parts.map(part => normalizeContestPart(
    part.replace(/\s*[([][^()[\]]*\b(?:remix|edit|version|mix|unplugged|acoustic|live|radio)\b[^()[\]]*[)\]]\s*$/i, '')
  ));
  return {fields, baseFields, key: JSON.stringify([...fields].sort())};
}

function contestSingleEdit(left, right) {
  const a = [...left];
  const b = [...right];
  if (a.length > b.length) return contestSingleEdit(right, left);
  if (b.length - a.length > 1 || a.length < 5) return false;
  let i = 0;
  while (i < a.length && a[i] === b[i]) i++;
  if (a.length < b.length) return a.slice(i).join('') === b.slice(i + 1).join('');
  return i < a.length && (
    a.slice(i + 1).join('') === b.slice(i + 1).join('') ||
    (a[i] === b[i + 1] && a[i + 1] === b[i] &&
      a.slice(i + 2).join('') === b.slice(i + 2).join(''))
  );
}

function findContestMatches(entries) {
  const byKey = new Map();
  const byField = new Map();
  const matches = [];
  for (const entry of entries) {
    const song = parseContestSong(entry.text);
    if (!song) continue;
    const current = {...entry, ...song};
    const exact = byKey.get(song.key);
    // One link to the first use per repeat keeps large groups compact.
    if (exact) {
      matches.push([exact, current, 'Likely duplicate']);
      continue;
    }
    const candidates = new Set(song.fields.flatMap(field => byField.get(field) || []));
    for (const previous of candidates) {
      const matchesOtherField = song.fields.some((field, index) => {
        const shared = previous.fields.indexOf(field);
        if (shared < 0) return false;
        const other = 1 - index;
        const previousOther = 1 - shared;
        return (song.baseFields[other] && song.baseFields[other] === previous.baseFields[previousOther]) ||
          contestSingleEdit(song.fields[other], previous.fields[previousOther]);
      });
      if (matchesOtherField) matches.push([previous, current, 'Possible duplicate']);
    }
    // Index one representative per exact group for fuzzy comparisons.
    byKey.set(song.key, current);
    for (const field of new Set(song.fields)) {
      if (!byField.has(field)) byField.set(field, []);
      byField.get(field).push(current);
    }
  }
  return matches;
}
