"""Guard for the programs on tomlegi: refuse to run unless config.yaml points at the InfluxDB on this machine.

tsdb.py falls back to the InfluxDB in the cloud that ZGoLB on rational uses. Writing there from tomlegi
would mix two sets of readings into the averages that control the charger.
"""

from urllib.parse import urlsplit

import yaml

with open("config.yaml") as f:
    config = yaml.safe_load(f)

if urlsplit(str(config.get("influx-url", ""))).hostname not in ("localhost", "127.0.0.1"):
    raise SystemExit("STOP: influx-url in config.yaml must be the InfluxDB on this machine")
