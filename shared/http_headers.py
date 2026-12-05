"""Safe formatting for HTTP response headers used in diagnostics."""

import re


def retry_after_seconds(headers):
    delay = headers.get("Retry-After", "")
    return int(delay) if re.fullmatch(r"[0-9]{1,10}", delay) else None


def retry_after_for_log(headers):
    delay = retry_after_seconds(headers)
    return f"{delay}s" if delay is not None else "unknown"
