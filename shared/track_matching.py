"""Compare music catalog titles and artist credits."""

import re

FEATURED = re.compile(r"\s*\((?:feat\.?|ft\.?|featuring)\s+([^()]+)\)", re.I)
CREDIT_SEPARATOR = re.compile(r"\s*[,;]\s*|\s+(?:&|and|x)\s+", re.I)
VERSION_SUFFIX = re.compile(
    r"\s*[\[(]([^()[\]]*\b(?:mix|remix|edit|version|live|acoustic|stripped|reimagined)\b"
    r"[^()[\]]*)[\])]$",
    re.I,
)
CREDIT_SUFFIX = re.compile(
    r"\s*(?:\((?:feat\.|ft\.|(?:feat|ft|featuring|with|duet with)\s+)\s*([^()]+)\)"
    r"|\[(?:feat\.|ft\.|(?:feat|ft|featuring|with|duet with)\s+)\s*([^\[\]]+)\])", re.I,
)
VERSUS_CREDIT = re.compile(r"\s*\(([^()]+\s+vs\.?\s+[^()]+)\)$", re.I)
INLINE_FEATURED = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+", re.I)
ALBUM_LABEL = re.compile(r"\s*(?:\(album version\)|\[album version\]| - album version)$", re.I)


def normalized(value):
    return " ".join(value.casefold().split())


def title_key(title):
    # Catalogs use both parentheses and a dash around the same version label.
    title = FEATURED.sub("", title)
    title = VERSION_SUFFIX.sub(r" - \1", title)
    return normalized(title)


def credits_match(credit, artists):
    if normalized(credit) in artists:
        return True
    names = [normalized(name) for name in CREDIT_SEPARATOR.split(credit)]
    return len(names) > 1 and all(name in artists for name in names)


def title_and_credits(title):
    credits = [first or second for first, second in CREDIT_SUFFIX.findall(title)]
    versus = VERSUS_CREDIT.search(title)
    if versus:
        credits.extend(re.split(r"\s+vs\.?\s+", versus[1], flags=re.I))
        title = title[:versus.start()]
    clean, *inline = INLINE_FEATURED.split(CREDIT_SUFFIX.sub("", title), maxsplit=1)
    clean = re.sub(r"\s+-\s+album version(?=\s+-\s+)", "", clean, flags=re.I)
    clean = ALBUM_LABEL.sub("", clean).strip()
    return clean, credits + inline
