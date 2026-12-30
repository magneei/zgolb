#!/usr/bin/env python3
"""Run the original charger-control.py on rational as standby for tomlegi.

charger-control.py is not modified or copied. It reads, calculates and stores as before, every minute. Only
the last step is different: the limit is sent to the charger only when tomlegi has not reported for
MASTER_MINUTES that it has set the limit. tomlegi's reports are in the same database as the readings, so
if the database fails, charger-control.py stops and is restarted, as before.

Without any reports from tomlegi, this does exactly the same as charger-control.py on its own.
"""

import os
import runpy

import requests

import status
import tsdb
import zaptec

MASTER_MINUTES = 5

_charger_set_amps = zaptec.charger_set_amps


def notify_home_assistant(report):
    url = tsdb.config.get("ha-webhook")
    if url:
        requests.post(url, json=report, timeout=status.TIMEOUT).raise_for_status()


reporter = status.Reporter(notify_home_assistant)


def set_amps_if_master_is_silent(charger_id, auth, amps):
    master_amps = tsdb.avg_measurement("master", "setpoint", minutes=MASTER_MINUTES)
    if master_amps is None:
        status.log(f"FALLBACK: no report from tomlegi for {MASTER_MINUTES} min, setting {amps} A")
        result = _charger_set_amps(charger_id, auth, amps)
        mode = "fallback"
    else:
        status.log(f"STANDBY: tomlegi is in control (average {master_amps:.1f} A), would set {amps} A, nothing sent")
        result = "standby"
        mode = "standby"
    reporter.report({"mode": mode, "amps": amps, "master_amps": master_amps and round(master_amps, 1)})
    return result


zaptec.charger_set_amps = set_amps_if_master_is_silent

if __name__ == "__main__":
    runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "charger-control.py"),
                   run_name="__main__")
