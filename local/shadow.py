#!/usr/bin/env python3
"""Run the original charger-control.py without letting it change the charger.

charger-control.py is not modified or copied. It reads the meter averages from the local InfluxDB and the
charger from Zaptec, and does all its calculations. Two things are blocked:
- zaptec.charger_set_amps is replaced by a function that only logs and stores the setpoint
- every HTTP request that is not a GET or the login to Zaptec is refused, whoever makes it
"""

import os
import runpy
import sys

import requests

# The shared modules are in the repo folder. config.yaml is read from the working folder, /etc/zgolb
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

LOGIN = ("POST", "https://api.zaptec.com/oauth/token")
_request = requests.Session.request


def read_only_request(self, method, url, *args, **kwargs):
    if method.upper() != "GET" and (method.upper(), url) != LOGIN:
        raise RuntimeError(f"Shadow mode: refused {method.upper()} request")
    return _request(self, method, url, *args, **kwargs)


requests.Session.request = read_only_request

import local_only  # stops here if the config points at the database in the cloud
import tsdb
import zaptec


def log_amps(charger_id, auth, amps):
    print(f"SHADOW: would set {amps} A, nothing sent\n", end="", flush=True)
    tsdb.insert_ts("shadow", "setpoint", float(amps))
    return "shadow mode"


def charger_info(*args):
    """Also store the limit the charger has, set by ZGoLB on rational, to compare with."""
    data = _charger_info(*args)
    if data and "ChargerMaxCurrent" in data:
        tsdb.insert_ts("shadow", "charger_limit", float(data["ChargerMaxCurrent"]))
    return data


_charger_info = zaptec.charger_info
zaptec.charger_info = charger_info
zaptec.charger_set_amps = log_amps

if __name__ == "__main__":
    runpy.run_path(os.path.join(REPO, "charger-control.py"), run_name="__main__")
