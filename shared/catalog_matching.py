"""Match VirtualDJ plays against normalized catalog candidates.

Adapted from Westie Radio at c10db79 and DJ Set Processor at b4c99ab.
Copyright (c) 2026 Koichi Tsunoda. Licensed under MIT.
"""

import re
import unicodedata

from shared.track_matching import (
    CREDIT_SEPARATOR,
    FEATURED,
    INLINE_FEATURED,
    credits_match,
    normalized,
    title_and_credits,
    title_key,
)

SOUNDTRACK_LABEL = re.compile(
    r'\s*(?:[\[(]|\s+-\s+)'
    r'(?:original song\s+)?from\s*(?:the\s+)?'
    r'(?:original motion picture\s+|dreamworks animation[\'’]s\s+)?'
    r'[“"”].+[“"”]\s*/?\s*(?:soundtrack(?:\s+version)?|an hbo original series)?[\])]?$',
    re.I,
)
COVER_LABEL = re.compile(r"\s*[\[(](?:[^()[\]]+\s+)?cover[\])]$", re.I)
RELEASE_LABEL = re.compile(
    r"\s*(?:[\[(]|\s+-\s+)(?:single version|(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?)"
    r"(?:[\])]$|$)", re.I,
)
EDIT_LABEL = re.compile(r"\s*(?:[\[(]|\s+-\s+)(?:radio|short) edit[\])]?$", re.I)
LOCAL_EDIT_LABEL = re.compile(r"\s*(?:\(contest partial edit\)|\[contest partial edit\]| - contest partial edit)$", re.I)
ACOUSTIC_LABEL = re.compile(r"\s*(?:\(acoustic(?: version)?\)|\[acoustic(?: version)?\]| - acoustic(?: version)?)$", re.I)
ACOUSTIC_ALBUM = re.compile(r"\bacoustic(?: version)?$", re.I)
CONTENT_LABEL = re.compile(
    r"\s*(?:[\[(]|\s+-\s+)(clean(?: version| edit)?|explicit(?: version)?)"
    r"(?:[\])]$|$)", re.I,
)
COVER_VERSION = re.compile(
    r"\b(?:acoustic|live|remix|mix|edit|version|instrumental|karaoke|clean|explicit|"
    r"stripped|remaster(?:ed)?|unplugged|demo)\b", re.I,
)
LIVE_LOCATION = re.compile(
    r"\s+(?:live (?:from|at)|recorded at)\s+(?:the\s+)?"
    r"(spotify studios\b.*|late show with\b.*)$", re.I,
)
QUERY_SUFFIX = re.compile(r"\s*(?:\([^()]*\)|\[[^\[\]]*\]|\s+-\s+[^-]+)$")
PARENTHETICAL = re.compile(r"\s+\(([^()]+)\)$")
RECORDING_QUALIFIER = re.compile(
    r"\b(?:rework|reprise|alternate|extended|session|rerecord(?:ed)?|sped|slowed|"
    r"mono|stereo|orchestral|medley|cover|bonus|single|radio|short)\b", re.I,
)
ALTERNATE_ALBUM = re.compile(
    r"\b(?:live (?:at|from|in)|remixes|sped up|slowed down)\b", re.I,
)
RECOVERY_WORDS = {
    "one": "1", "two": "2", "ii": "2", "three": "3", "u": "you",
}
def tolerant_key(text):
    folded = unicodedata.normalize("NFKD", text.casefold().replace("®", "").replace("™", ""))
    folded = "".join(char for char in folded
                     if not unicodedata.combining(char) and char not in "'’")
    return " ".join(re.sub(r"[^\w]+", " ", folded).split())


def artist_key(name):
    key = tolerant_key(name)
    if re.fullmatch(r"(?:[a-z] ){2,}[a-z]", key):
        key = key.replace(" ", "")
    return key


def recovery_title_key(title):
    without_soundtrack = SOUNDTRACK_LABEL.sub("", title).strip()
    return tolerant_key(title_key(RELEASE_LABEL.sub("", without_soundtrack)).replace("&", " and "))


def equivalent_title_key(title):
    key = recovery_title_key(title)
    words = LIVE_LOCATION.sub(r" live \1", key).split()
    return " ".join(RECOVERY_WORDS.get(word, word) for word in words)


def has_recovery_credit(credit, artists):
    if artist_key(credit) in artists:
        return True
    names = re.split(r"\s+with\s+", credit, flags=re.I)
    names = [name for part in names for name in CREDIT_SEPARATOR.split(part)]
    if len(names) > 1 and all(artist_key(name) in artists for name in names):
        return True
    # Some duo credits use one surname for both artists.
    if len(names) == 2 and len(names[0].split()) == 1 and len(names[1].split()) == 2:
        surname = names[1].split()[-1]
        return artist_key(names[1]) in artists and artist_key(f"{names[0]} {surname}") in artists
    return False


def recording_key(track):
    return (track.get("external_ids", {}).get("isrc")
            or track.get("linked_from", {}).get("uri") or track["uri"])


def is_clean_counterpart(clean, explicit):
    if clean.get("explicit") is not False or explicit.get("explicit") is not True:
        return False
    if not clean.get("duration_ms") or not explicit.get("duration_ms"):
        return False
    delta = abs(clean["duration_ms"] - explicit["duration_ms"])
    if delta and (delta > 250 or not clean.get("album", {}).get("name")
                  or clean["album"]["name"] != explicit.get("album", {}).get("name")):
        return False
    if title_key(clean["name"]) != title_key(explicit["name"]):
        return False
    return ([a.get("id") or artist_key(a["name"]) for a in clean["artists"]]
            == [a.get("id") or artist_key(a["name"]) for a in explicit["artists"]])


def choose_recording(matches, duration_ms=None):
    studio = {
        key: track for key, track in matches.items()
        if not ALTERNATE_ALBUM.search(track.get("album", {}).get("name", ""))
    }
    matches = studio or matches
    if len(matches) == 1:
        return next(iter(matches.values()))["uri"]
    if len(matches) == 2:
        first, second = matches.values()
        if is_clean_counterpart(first, second):
            return first["uri"]
        if is_clean_counterpart(second, first):
            return second["uri"]
    if duration_ms is not None:
        close = [
            track for track in matches.values()
            if track.get("duration_ms") and abs(track["duration_ms"] - duration_ms) <= 2000
        ]
        if close:
            return min(close, key=lambda track: abs(track["duration_ms"] - duration_ms))["uri"]
    if matches:
        return next(iter(matches.values()))["uri"]
    return None


def prefer_clean(track, candidates):
    if track.get("explicit") is True:
        for candidate in candidates:
            if is_clean_counterpart(candidate, track):
                return candidate["uri"]
    return track["uri"]


def parenthetical_title(title):
    suffix = PARENTHETICAL.search(title)
    if suffix and not (COVER_VERSION.search(suffix[1]) or RECORDING_QUALIFIER.search(suffix[1])):
        return title[:suffix.start()].strip(), suffix[1]
    return title, None


def recover_parenthetical(search, query_for, artist, names, candidates, duration_ms):
    source_titles = {title_key(name) for name in names}
    subtitle_titles = set()
    for name in names:
        base, subtitle = parenthetical_title(name)
        if subtitle and title_and_credits(name) == (name, []):
            subtitle_titles.add(title_key(base))
            for track in search(query_for(base, artist)):
                candidates[track["uri"]] = track

    album_matches = {}
    subtitle_matches = {}
    for track in candidates.values():
        if not credits_match(artist, {normalized(entry["name"]) for entry in track["artists"]}):
            continue
        name = track["name"]
        base, suffix = parenthetical_title(name)
        album = track.get("album", {}).get("name", "")
        key = recording_key(track)
        if suffix and normalized(suffix) == normalized(album) and title_key(base) in source_titles:
            album_matches.setdefault(key, track)
        if title_key(name) in subtitle_titles:
            subtitle_matches.setdefault(key, track)
    return choose_recording(album_matches or subtitle_matches, duration_ms)


def recover_track(search, query_for, artist, names, candidates, duration_ms):
    lead, *inline_guests = INLINE_FEATURED.split(artist, maxsplit=1)
    expected = {}
    expected_edit = {}
    expected_local_edit = {}
    expected_acoustic = {}
    queries = []
    for name in names:
        cover = COVER_LABEL.search(name)
        lookup_name = name[:cover.start()].strip() if cover and not COVER_VERSION.search(cover[0]) else name
        clean, guests = title_and_credits(lookup_name)
        content = CONTENT_LABEL.search(clean)
        explicit = None
        if content:
            explicit = content[1].casefold().startswith("explicit")
            clean = clean[:content.start()].strip()
        source = (clean, inline_guests + guests, lookup_name != name, explicit)
        expected.setdefault(equivalent_title_key(clean), []).append(source)
        core = EDIT_LABEL.sub("", clean).strip()
        expected_edit.setdefault(equivalent_title_key(core), []).append(source)
        if core != clean:
            queries.append(f"{lead} {core}")
        local_base = LOCAL_EDIT_LABEL.sub("", clean).strip()
        if local_base != clean:
            expected_local_edit.setdefault(equivalent_title_key(local_base), []).append(source)
            queries.append(f"{lead} {local_base}")
        acoustic_base = ACOUSTIC_LABEL.sub("", clean).strip()
        if acoustic_base != clean:
            expected_acoustic.setdefault(equivalent_title_key(acoustic_base), []).append(source)
            queries.append(query_for(acoustic_base, lead, album="acoustic"))
        if clean != name or lead != artist:
            queries.append(query_for(clean, lead))
        shorter = RELEASE_LABEL.sub("", SOUNDTRACK_LABEL.sub("", clean)).strip()
        if shorter != clean:
            queries.append(query_for(shorter, lead))
        key = recovery_title_key(clean)
        equivalent = equivalent_title_key(clean)
        first_artist = CREDIT_SEPARATOR.split(lead, maxsplit=1)[0]
        if lookup_name != name or key != equivalent:
            query_title = clean if lookup_name != name else equivalent
            queries.append(f"{query_title} {first_artist}")
        elif guests or inline_guests:
            core = QUERY_SUFFIX.sub("", clean).strip() or clean
            queries.append(" ".join((first_artist, *inline_guests, *guests, core)))
    for query in dict.fromkeys(queries):
        for track in search(query):
            candidates[track["uri"]] = track

    full_title_matches = {}
    shortened_title_matches = {}
    acoustic_matches = {}
    edit_matches = {}
    for track in candidates.values():
        clean, guests = title_and_credits(track["name"])
        title = equivalent_title_key(clean)
        sources = expected.get(title)
        inferred_matches = None
        if not sources and ACOUSTIC_ALBUM.search(track.get("album", {}).get("name", "")):
            sources = expected_acoustic.get(title)
            if sources:
                inferred_matches = acoustic_matches
        if not sources:
            core = EDIT_LABEL.sub("", clean).strip()
            sources = [
                source for source in expected_edit.get(equivalent_title_key(core), ())
                if bool(EDIT_LABEL.search(source[0])) != (core != clean)
            ]
            sources.extend(expected_local_edit.get(title, ()))
            inferred_matches = edit_matches
        if not sources:
            continue
        credits = {artist_key(entry["name"]) for entry in track["artists"]}
        if not has_recovery_credit(lead, credits):
            continue
        full_title = tolerant_key(title_key(clean))
        for source_title, source_guests, is_cover, explicit in sources:
            source_release = RELEASE_LABEL.search(source_title)
            if source_release and re.search(r"\d{4}", source_release[0]):
                track_release = RELEASE_LABEL.search(clean)
                if not track_release or re.findall(r"\d{4}", source_release[0]) != re.findall(r"\d{4}", track_release[0]):
                    continue
            if explicit is not None and track.get("explicit") is not explicit:
                continue
            if is_cover and artist_key(track["artists"][0]["name"]) != artist_key(lead):
                continue
            if all(has_recovery_credit(guest, credits) for guest in (*source_guests, *guests)):
                if inferred_matches is not None:
                    matches = inferred_matches
                elif full_title == tolerant_key(title_key(source_title)) or (
                    source_release and "remaster" in source_release[0].casefold()
                    and (track_release := RELEASE_LABEL.search(clean))
                    and "remaster" in track_release[0].casefold()
                ):
                    matches = full_title_matches
                else:
                    matches = shortened_title_matches
                matches.setdefault(recording_key(track), track)
    matches = full_title_matches or shortened_title_matches or acoustic_matches or edit_matches
    if matches:
        return choose_recording(matches, duration_ms)
    return recover_parenthetical(search, query_for, artist, names, candidates, duration_ms)


def recording_title_parts(title):
    clean, guests = title_and_credits(title)
    qualifiers = []
    while suffix := QUERY_SUFFIX.search(clean):
        if not (COVER_VERSION.search(suffix[0]) or RECORDING_QUALIFIER.search(suffix[0])):
            break
        qualifiers.append(tolerant_key(suffix[0]))
        clean = clean[:suffix.start()].strip()
    return equivalent_title_key(clean), qualifiers, guests


def rank_base_matches(candidates, artist, title, duration_ms):
    lead, *inline_guests = INLINE_FEATURED.split(artist, maxsplit=1)
    base, qualifiers, guests = recording_title_parts(title)
    requested_guests = [*inline_guests, *guests]
    content = CONTENT_LABEL.search(title)
    ranked = []
    for track in candidates:
        candidate_base, versions, title_guests = recording_title_parts(track["name"])
        if not track["artists"] or candidate_base != base:
            continue
        if not has_recovery_credit(lead, {artist_key(track["artists"][0]["name"])}):
            continue
        credits = {artist_key(name) for name in title_guests}
        credits.update(artist_key(entry["name"]) for entry in track["artists"][1:])
        missing_guests = sum(not has_recovery_credit(guest, credits) for guest in requested_guests)
        content_mismatch = bool(content) and track.get("explicit") is not content[1].casefold().startswith("explicit")
        duration = track.get("duration_ms")
        distance = abs(duration - duration_ms) if duration and duration_ms else float("inf")
        version_mismatch = versions != qualifiers and not (
            len(versions) == len(qualifiers)
            and all(actual.startswith(expected + " ") or actual == expected
                    for actual, expected in zip(versions, qualifiers))
        )
        ranked.append(((missing_guests, version_mismatch, content_mismatch, distance), track["uri"]))
    return min(ranked, key=lambda item: item[0])[1] if ranked else None


def match_track(
    fetch, query_for, artist, title, remix, *, duration_ms=None,
):
    """Return the best playable candidate ID using provider-supplied catalog search.

    Candidates contain uri (the provider ID), name, and artists. Optional
    fields include duration_ms, explicit, album.name, and external_ids.isrc.
    """
    # VirtualDJ can put the same version in both title and remix fields.
    if remix:
        base = re.sub(
            rf"(?:\s*\({re.escape(remix)}\)|\s*\[{re.escape(remix)}\]|"
            rf"\s+-\s+{re.escape(remix)})$", "", title, flags=re.I
        ).rstrip()
        names = tuple(dict.fromkeys((f"{base} ({remix})", f"{base} - {remix}")))
        if base != title:
            names = (title, *[name for name in names if name != title])
    else:
        names = (title,)
    exact_titles = {normalized(name) for name in names}
    title_keys = {title_key(name) for name in names}
    cover = COVER_LABEL.search(title)
    credit_title = title[:cover.start()] if cover and not COVER_VERSION.search(cover[0]) else title
    source_title, featured = title_and_credits(credit_title)
    content = CONTENT_LABEL.search(source_title)
    requested_explicit = content[1].casefold().startswith("explicit") if content else None
    queries = [query_for(name, artist) for name in names]
    exact_query_count = len(queries)
    lead = CREDIT_SEPARATOR.split(artist, maxsplit=1)[0]
    for name in names:
        clean = FEATURED.sub("", name)
        queries.extend((query_for(clean, artist), query_for(clean, lead)))
    queries.extend(f"{FEATURED.sub('', name)} {artist}" for name in names)

    search_results = {}

    def search(query):
        if query not in search_results:
            search_results[query] = [
                item for item in fetch(query)
            ]
        return search_results[query]

    fallback = {}
    candidates = {}
    alias_matches = {}
    lead_matches = {}
    source_credit = normalized(artist)
    allow_lead_match = lead != artist or bool(featured)
    lead_credit = normalized(lead)
    for index, query in enumerate(dict.fromkeys(queries)):
        items = search(query)
        exact_matches = {}
        for item in items:
            candidates[item["uri"]] = item
            if requested_explicit is not None and item.get("explicit") is not requested_explicit:
                continue
            artists = {normalized(entry["name"]) for entry in item["artists"]}
            artist_keys = {artist_key(entry["name"]) for entry in item["artists"]}
            if not all(has_recovery_credit(guest, artist_keys) for guest in featured):
                continue
            if normalized(item["name"]) in exact_titles and normalized(artist) in artists:
                exact_matches.setdefault(recording_key(item), item)
                continue
            if title_key(item["name"]) not in title_keys:
                continue
            recording = recording_key(item)
            if credits_match(artist, artists):
                fallback.setdefault(recording, item)
            aliases = {alias.strip() for name in artists
                       for alias in re.findall(r"\(([^()]+)\)$", name)}
            if source_credit in aliases:
                alias_matches.setdefault(recording, item)
            if allow_lead_match and lead_credit in artists:
                lead_matches.setdefault(recording, item)
        if exact_matches:
            uri = choose_recording(exact_matches, duration_ms)
            return prefer_clean(candidates[uri], items) if requested_explicit is None else uri
        if fallback and index >= exact_query_count - 1:
            uri = choose_recording(fallback, duration_ms)
            return prefer_clean(candidates[uri], candidates.values()) if requested_explicit is None else uri
    if alias_matches or lead_matches:
        return choose_recording(alias_matches or lead_matches, duration_ms)
    recovered = recover_track(search, query_for, artist, names, candidates, duration_ms)
    if recovered is not None:
        return recovered
    return rank_base_matches(candidates.values(), artist, names[0], duration_ms)
