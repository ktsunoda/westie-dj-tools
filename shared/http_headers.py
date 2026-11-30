"""Safe formatting for HTTP response headers used in diagnostics."""

import re


def retry_after_for_log(headers):
    delay = headers.get("Retry-After", "")
    return f"{delay}s" if re.fullmatch(r"[0-9]{1,10}", delay) else "unknown"
