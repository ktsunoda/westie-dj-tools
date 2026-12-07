"""Bounded retries for safe HTTP reads."""

from time import sleep

from shared.http_headers import retry_after_seconds

RETRYABLE_READ_STATUSES = {429, 500, 502, 503, 504}
READ_RETRIES = 2


def request_with_read_retries(send, method, *, label, logger):
    """Send a request and retry eligible GET responses within a 30-second wait budget."""
    wait_budget = 30
    for attempt in range(READ_RETRIES + 1):
        response = send()
        if method != "GET" or response.status_code not in RETRYABLE_READ_STATUSES:
            break
        delay = retry_after_seconds(response.headers)
        delay = 2 ** (attempt + 1) if delay is None else max(1, delay)
        if attempt == READ_RETRIES or delay > wait_budget:
            break
        logger.warning(
            "%s %s returned HTTP %s; retrying in %ss (retry %s/%s)",
            label, method, response.status_code, delay, attempt + 1, READ_RETRIES,
        )
        sleep(delay)
        wait_budget -= delay
    if attempt and 200 <= response.status_code < 300:
        logger.info("%s %s recovered after %s retries", label, method, attempt)
    return response
