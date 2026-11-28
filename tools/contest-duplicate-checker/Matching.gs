// The same code runs in Apps Script and the offline Node test harness.
function normalizeContestPart(value) {
  return value.normalize('NFKD').toLowerCase().replace(/\p{M}/gu, '')
    .replace(/['’]/g, '').replace(/&/g, ' and ')
    .replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
}

function parseContestSong(text) {
  const original = text.trim();
  const withoutTempo = original.replace(/^\d{2,3}(?:\.\d+)?\s*(?:bpm\s*)?[-–—:|]\s*/i, '');
  const separator = /\s+-\s*|\s*-\s+|\s*[–—|]\s*/;
  const candidates = [withoutTempo, original];
  const parts = candidates.map(value => value.split(separator)).find(fields => fields.length === 2)
    // One bare hyphen can be interpreted as a separator when another entry corroborates the pair.
    || candidates.filter(value => !separator.test(value))
      .map(value => value.split('-')).find(fields => fields.length === 2);
  if (!parts) return null;
  const fields = parts.map(normalizeContestPart);
  if (fields.some(field => !field)) return null;
  const baseFields = parts.map(part => normalizeContestPart(
    part.replace(/\s*[([][^()[\]]*\b(?:remix|edit|version|mix|unplugged|acoustic|live|radio|cover|stripped)\b[^()[\]]*[)\]]\s*$/i, '')
  ));
  const titleArtists = new Set();
  // Entries can be title-first or artist-first, so index both interpretations.
  for (const [index, title] of baseFields.entries()) {
    if (!title) continue;
    const credits = parts[1 - index].split(/\s*[,;]\s*|\s+(?:&|feat\.?|ft\.?|featuring)\s+/i);
    for (const credit of credits) {
      const artist = normalizeContestPart(credit);
      if (artist) titleArtists.add(JSON.stringify([title, artist]));
    }
  }
  return {fields, baseFields, titleArtists, key: JSON.stringify([...fields].sort())};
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
  const byTitleArtist = new Map();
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
    const versionMatches = new Set([...song.titleArtists].flatMap(key => byTitleArtist.get(key) || []));
    const candidates = new Set([...song.fields.flatMap(field => byField.get(field) || []), ...versionMatches]);
    for (const previous of candidates) {
      const matchesOtherField = song.fields.some((field, index) => {
        const shared = previous.fields.indexOf(field);
        if (shared < 0) return false;
        const other = 1 - index;
        const previousOther = 1 - shared;
        return (song.baseFields[other] && song.baseFields[other] === previous.baseFields[previousOther]) ||
          contestSingleEdit(song.fields[other], previous.fields[previousOther]);
      });
      if (versionMatches.has(previous) || matchesOtherField) matches.push([previous, current, 'Possible duplicate']);
    }
    // Index one representative per exact group for fuzzy comparisons.
    byKey.set(song.key, current);
    for (const key of song.titleArtists) {
      if (!byTitleArtist.has(key)) byTitleArtist.set(key, []);
      byTitleArtist.get(key).push(current);
    }
    for (const field of new Set(song.fields)) {
      if (!byField.has(field)) byField.set(field, []);
      byField.get(field).push(current);
    }
  }
  return matches;
}
