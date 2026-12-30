"""Tell others how ZGoLB is doing, without ever disturbing the control of the charger.

Reporter.report() returns at once and never raises. The work is done in a background thread, where each
action may fail on its own. If an earlier report is still being sent, the new one is dropped.
"""

import queue
import threading
import time

# A report that has waited longer than this says nothing about now
MAX_AGE = 60
# Seconds to connect and to wait for an answer
TIMEOUT = (5, 10)


def log(*parts):
    print(" ".join(map(str, parts)) + "\n", end="", flush=True)


class Reporter:
    def __init__(self, *actions):
        self.actions = actions
        self.reports = queue.Queue(maxsize=1)
        threading.Thread(target=self._run, daemon=True).start()

    def report(self, status):
        try:
            self.reports.put_nowait((time.monotonic(), status))
        except queue.Full:
            log("Status report dropped: the previous one is not finished")

    def _run(self):
        while True:
            queued, status = self.reports.get()
            if time.monotonic() - queued > MAX_AGE:
                log("Status report dropped: too old")
                continue
            for action in self.actions:
                try:
                    action(status)
                except Exception as error:
                    # Only the type: the message can hold an address with a secret in it
                    log("Status report failed:", action.__name__, type(error).__name__,
                        getattr(getattr(error, "response", None), "status_code", ""))
