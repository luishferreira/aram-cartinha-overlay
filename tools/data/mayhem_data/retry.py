"""Retry of transient failures for the data collectors, never of a block.

Only failures that say nothing about access are repeated: network errors, timeouts and
HTTP 5xx (including non-standard codes such as ARAMGG's 545; its documentation says upstream
failures refund the reserved credits). 401, 403, 404, 429 and any other 4xx stop at once, as
does a changed format: blocks and quotas are never worked around.
"""
import socket
import time
from urllib.error import HTTPError, URLError

ATTEMPTS = 3
DELAYS = (30, 120)   # seconds before the 2nd and the 3rd attempt


def status_of(error):
    if isinstance(error, HTTPError):
        return error.code
    response = getattr(error, 'response', None)  # requests.HTTPError
    return getattr(response, 'status_code', None)


def transient(error):
    status = status_of(error)
    if status is not None:
        return status >= 500
    if isinstance(error, (URLError, TimeoutError, ConnectionError, socket.timeout)):
        return True
    try:
        import requests
    except ImportError:
        return False
    return isinstance(error, (requests.ConnectionError, requests.Timeout))


def server_error(error):
    """Only an HTTP 5xx answer: for paid requests, where a timeout may already have been charged."""
    status = status_of(error)
    return status is not None and status >= 500


def retrying(action, label, attempts=ATTEMPTS, delays=DELAYS, sleep=time.sleep, log=print, retry_on=transient):
    """Run action(); on a transient failure wait and try again, up to `attempts` times."""
    for attempt in range(1, attempts+1):
        try:
            return action()
        except Exception as error:
            if attempt == attempts or not retry_on(error):
                raise
            delay = delays[min(attempt-1, len(delays)-1)]
            status = status_of(error)
            reason = f'HTTP {status}' if status is not None else type(error).__name__
            log(f'{label}: transient {reason}, retry {attempt}/{attempts-1} in {delay}s', flush=True)
            sleep(delay)
