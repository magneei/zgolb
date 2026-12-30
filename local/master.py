#!/usr/bin/env python3
"""Run the original charger-control.py on tomlegi, in control of the charger.

charger-control.py is not modified or copied. After each time it has set the limit, and only if Zaptec
accepted it, a report is sent in the background to the database that ZGoLB on rational reads (standby.py).
rational takes over when the reports stop. Whether the reports get through or not, the control goes on.
"""

import json
import os
import runpy
import sys
import time

import requests

# The shared modules are in the repo folder. config.yaml is read from the working folder, /etc/zgolb
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import local_only  # stops here if the config points at the database in the cloud
import status
import tsdb
import zaptec

STATUS_FILE = os.path.join(os.environ.get("RUNTIME_DIRECTORY", "/run/zgolb"), "status.json")
config = local_only.config
for name in ("cloud-url", "cloud-token"):
    if str(config.get(name) or "fill-in") == "fill-in":
        # Without reports, rational would also set the limit
        raise SystemExit(f"STOP: {name} is missing in config.yaml, so rational would not know that tomlegi is in control")

last_heartbeat = None


def write_to_cloud(line):
    response = requests.post(
        config["cloud-url"].rstrip("/") + "/api/v2/write", params={"org": "charge", "bucket": "zgolb"},
        headers={"Authorization": f"Token {config['cloud-token']}"},
        data=line, timeout=status.TIMEOUT, allow_redirects=False,
    )
    response.raise_for_status()
    if response.status_code != 204:
        raise RuntimeError("not stored")


def tell_rational(report):
    global last_heartbeat
    write_to_cloud(f"master setpoint={float(report['amps'])}")
    last_heartbeat = int(time.time())


def write_status_file(report):
    """For the watchdog on tomlegi, which passes it on to Home Assistant."""
    temporary = STATUS_FILE + ".new"
    with open(temporary, "w") as f:
        json.dump({**report, "heartbeat": last_heartbeat}, f)
    os.chmod(temporary, 0o644)
    os.replace(temporary, STATUS_FILE)


def store_locally(report):
    tsdb.insert_ts("master", "setpoint", float(report["amps"]))


reporter = status.Reporter(tell_rational, write_status_file, store_locally)
_charger_set_amps = zaptec.charger_set_amps


def set_amps_and_report(charger_id, auth, amps):
    result = _charger_set_amps(charger_id, auth, amps)  # raises if Zaptec did not accept it
    status.log(f"MASTER: set {amps} A")
    reporter.report({"mode": "master", "time": int(time.time()), "amps": amps})
    return result


zaptec.charger_set_amps = set_amps_and_report

if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        # Can the reports get through? Under another name, so rational does not step back. Changes nothing else
        try:
            write_to_cloud("master_check ok=1")
        except Exception as error:
            code = getattr(getattr(error, "response", None), "status_code", "no answer")
            raise SystemExit(f"STOP: writing to the cloud database failed: {type(error).__name__} {code}")
        print("The database rational reads accepts reports from tomlegi")
        raise SystemExit(0)
    runpy.run_path(os.path.join(REPO, "charger-control.py"), run_name="__main__")
