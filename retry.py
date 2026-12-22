"""Retry short InfluxDB Cloud hiccups (HTTP 503 about once a day) instead of crashing on the first one."""

import time

from icecream import ic
from influxdb_client.rest import ApiException
from urllib3.exceptions import ProtocolError

# Seconds to wait before each new attempt. Keep it short: charger-control must not stall, and
# ts-extractor's watchdog fires after 180 s.
DELAYS = (1, 3)


def is_transient(error):
    """True for errors that fail fast and usually pass: HTTP 429/5xx and dropped connections.

    Timeouts and refused connections are left out on purpose. urllib3 has already spent up to 10 s per
    attempt on those, so retrying here could stall the caller for minutes. They crash the script and
    systemd restarts it."""
    if isinstance(error, ApiException):
        return error.status == 429 or 500 <= (error.status or 0) <= 599
    return isinstance(error, ProtocolError)


def call(func):
    """Return func(), retrying transient errors. The last error is raised unchanged."""
    for delay in DELAYS:
        try:
            return func()
        except Exception as error:
            if not is_transient(error):
                raise
            ic("InfluxDB call failed, retrying", type(error).__name__, getattr(error, "status", None), delay)
        time.sleep(delay)
    return func()
