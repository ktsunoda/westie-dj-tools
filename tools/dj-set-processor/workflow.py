"""Order tagged playlists and persist each workflow's result independently."""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from spotify_output import SpotifyReauthorizationRequired
from shared.virtualdj import parse_m3u

LOGGER = logging.getLogger(__name__)
TAG_GROUP = re.compile(r" (?P<group>\([^()]*\)|\[[^\[\]]*\])\.m3u$")
SET_NAME = re.compile(r"(?P<date>[0-9]{4}\.[0-9]{2}\.[0-9]{2}) (?:(?P<part>[0-9]{2}) )?(?P<event>.+)")
WORKFLOWS = ("DH", "SP")
VALID_TOKENS = {code + marker for code in WORKFLOWS for marker in ("", " ✅", " ❌", " ⚠️")}
STATUS_KEYS = {code: f"westie_djsp_{code}" for code in WORKFLOWS}
SPOTIFY_BLOCKED = "SP ⛔️"
VALID_TOKENS.add(SPOTIFY_BLOCKED)


@dataclass(frozen=True)
class SetFile:
    file_id: str
    stem: str
    delimiter: str
    tokens: tuple[str, ...]
    played_on: date
    part: int | None
    event: str
    statuses: dict[str, str] = field(default_factory=dict)

    def status(self, token):
        return self.statuses.get(STATUS_KEYS[token])

    @property
    def spotify_name(self):
        return f"{self.played_on:%Y.%m.%d} {self.event}"

    def filename(self, tokens):
        closing = ")" if self.delimiter == "(" else "]"
        return f"{self.stem} {self.delimiter}{'; '.join(tokens)}{closing}.m3u"


def parse_filename(file_id, filename, statuses=None):
    group = TAG_GROUP.search(filename)
    if group is None:
        return None
    tokens = tuple(token.strip() for token in group["group"][1:-1].split(";"))
    tokens = tuple(
        SPOTIFY_BLOCKED if token == "SP ⛔"
        else token + "️" if token in {"DH ⚠", "SP ⚠"}
        else token
        for token in tokens
    )
    if not any(token in WORKFLOWS or token == SPOTIFY_BLOCKED for token in tokens):
        return None
    if any(token not in VALID_TOKENS for token in tokens):
        raise ValueError("Invalid workflow token")
    if len({token.split()[0] for token in tokens}) != len(tokens):
        raise ValueError("Duplicate workflow token")

    stem = filename[:group.start()]
    fields = SET_NAME.fullmatch(stem)
    if fields is None or not fields["event"].strip():
        raise ValueError("Expected a date and event name")
    played_on = date.fromisoformat(fields["date"].replace(".", "-"))
    part = int(fields["part"]) if fields["part"] is not None else None
    return SetFile(file_id, stem, group["group"][0], tokens, played_on, part, fields["event"].strip(), statuses or {})


def run_workflows(files, download, rename, outputs, *, save_status, check_spotify_auth=None):
    """Run configured output callbacks and return a process exit code.

    Files carry the Drive ID, filename, and app properties. Outputs must
    call before_write before mutating the destination.
    """
    playlists = []
    failed = False
    for item in files:
        try:
            playlist = parse_filename(*item)
        except ValueError:
            LOGGER.error("Filename validation failed")
            failed = True
            continue
        if playlist is not None and (
            any(token in outputs for token in playlist.tokens)
            or (check_spotify_auth is not None and SPOTIFY_BLOCKED in playlist.tokens)
        ):
            playlists.append(playlist)

    spotify_blocked = False
    spotify_probe_failed = False
    spotify_recovered = False
    if check_spotify_auth is not None and any(SPOTIFY_BLOCKED in p.tokens for p in playlists):
        try:
            check_spotify_auth()
        except SpotifyReauthorizationRequired:
            spotify_blocked = True
            LOGGER.info("Spotify authorization is still blocked")
        except Exception:
            spotify_probe_failed = True
            failed = True
            LOGGER.error("Spotify authorization check failed")
        else:
            spotify_recovered = True

    history_parts = {}
    if "DH" in outputs:
        for playlist in playlists:
            if "DH" in playlist.tokens and playlist.status("DH") is None:
                key = (playlist.played_on, playlist.event)
                history_parts.setdefault(key, Counter())[playlist.part] += 1
    ambiguous = {
        key for key, parts in history_parts.items()
        if any(count > 1 for count in parts.values()) or (None in parts and len(parts) > 1)
    }

    playlists.sort(key=lambda item: (
        item.played_on, item.event, -1 if item.part is None else item.part, item.file_id
    ))
    for playlist in playlists:
        tracks = None
        if (
            ("DH" in playlist.tokens and "DH" in outputs and playlist.status("DH") is None)
            or ("SP" in outputs and playlist.status("SP") is None
                and not spotify_blocked and not spotify_probe_failed
                and ("SP" in playlist.tokens
                     or (spotify_recovered and SPOTIFY_BLOCKED in playlist.tokens)))
        ):
            stage = "download"
            try:
                contents = download(playlist.file_id)
                stage = "parse"
                tracks = parse_m3u(contents)
                if not tracks:
                    raise ValueError("Playlist contains no tracks")
            except Exception:
                tracks = None
                LOGGER.error("Playlist %s failed", stage)

        tokens = list(playlist.tokens)
        for index, original in enumerate(playlist.tokens):
            token = "SP" if original == SPOTIFY_BLOCKED and spotify_recovered else original
            if token not in outputs or (token == "SP" and spotify_probe_failed):
                continue
            success = False
            review = False
            started = False
            status_failed = False
            saved = playlist.status(token)

            def before_write():
                nonlocal started, status_failed
                try:
                    save_status(playlist.file_id, STATUS_KEYS[token], "pending")
                except Exception:
                    status_failed = True
                    raise
                started = True

            if saved == "done":
                # The output was confirmed in an earlier run; repair the filename only.
                success = True
            elif saved is not None:
                LOGGER.error("%s has a pending destination write; verify the destination before retrying.", token)
                review = True
            elif token == "DH" and (playlist.played_on, playlist.event) in ambiguous:
                LOGGER.error("DH ordering validation failed")
            elif tracks is not None and not (token == "SP" and spotify_blocked):
                try:
                    outputs[token](playlist, tracks, before_write=before_write)
                except SpotifyReauthorizationRequired:
                    LOGGER.error(
                        "Spotify rejected the refresh token. Reauthorize Spotify to resume exports."
                    )
                    spotify_blocked = True
                    failed = True
                except Exception:
                    if status_failed:
                        LOGGER.error("%s could not record pending status; no destination write sent.", token)
                        failed = True
                        continue
                    review = started
                    if review:
                        LOGGER.error("%s write outcome uncertain; verify the destination before retrying.", token)
                    else:
                        LOGGER.error("%s output failed", token)
                else:
                    if started:
                        try:
                            save_status(playlist.file_id, STATUS_KEYS[token], "done")
                        except Exception:
                            LOGGER.error("%s completed, but its durable status could not be confirmed.", token)
                            failed = True
                            break
                    success = True
            if review:
                failed = True
                tokens[index] = f"{token} ⚠️"
            elif token == "SP" and spotify_blocked and not success:
                if original == SPOTIFY_BLOCKED:
                    continue
                tokens[index] = SPOTIFY_BLOCKED
            else:
                failed |= not success
                tokens[index] = f"{token} {'✅' if success else '❌'}"
            try:
                rename(playlist.file_id, playlist.filename(tokens))
            except Exception:
                LOGGER.error(
                    "%s status rename failed (output confirmed: %s). "
                    "The workflow may still be pending.", token, success,
                )
                failed = True
                break

    return int(failed)
