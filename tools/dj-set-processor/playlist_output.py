"""Common playlist naming and authorization signals."""


class ReauthorizationRequired(Exception):
    """The provider needs fresh user authorization."""


def playlist_title(playlist, tracks):
    name = playlist.playlist_name
    first_play_time = tracks[0].get("play_time", "").strip()
    return f"{name} ({first_play_time})" if first_play_time else name
