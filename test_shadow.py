"""Tests for shadow mode on tomlegi: python -m unittest test_shadow (needs local/requirements.txt).

Each test runs in its own process, in a folder with only a made-up config.yaml (like /etc/zgolb), and
nothing reaches the network.
"""

import os
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.abspath(__file__))
CONFIG = """influx-url: {url}
influx-token: t
zaptec-user: u
zaptec-password: p
zaptec-charger-id: CH
current-threshold: 25
"""
# Fakes the network under requests and records what would have been sent, then loads shadow.py
FAKE_NETWORK = """
import json, runpy, sys, time, types
from requests import adapters, models
wire = []
STATE = [{"StateId": i, "ValueAsString": v} for i, v in ((1, "7.34"), (2, "0"), (3, "7.45"), (4, "20"))]
def send(self, request, **kwargs):
    wire.append((request.method, request.url))
    body = {"expires_in": 3600, "access_token": "x", "Observations": {
        "CurrentPhase1": 1, "CurrentPhase2": 2, "CurrentPhase3": 3, "ChargerMaxCurrent": 4}}
    response = models.Response()
    response.status_code = 200
    response._content = json.dumps(STATE if request.url.endswith("/state") else body).encode()
    return response
adapters.HTTPAdapter.send = send
stored = []
averages = {"currentL1": 20.19, "currentL2": 16.26, "currentL3": 22.98,
            "current_l1": 7.34, "current_l2": 0.0, "current_l3": 7.45}
sys.modules["tsdb"] = types.SimpleNamespace(
    insert_ts=lambda *row: stored.append(row), avg_measurement=lambda m, field, minutes=5: averages.get(field))
sys.path.insert(0, REPO + "/local")
import shadow, requests, zaptec
"""


class ShadowTest(unittest.TestCase):
    def run_python(self, code, url="http://127.0.0.1:8086"):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "config.yaml"), "w") as f:
                f.write(CONFIG.format(url=url))
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            code = f"REPO = {REPO!r}\n" + code
            return subprocess.run([sys.executable, "-c", code], cwd=folder, env=env,
                                  capture_output=True, text=True, timeout=60)

    def check(self, code):
        result = self.run_python(FAKE_NETWORK + code)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_original_charger_control_runs_but_cannot_change_the_charger(self):
        # The snapshot from 18.12.2026 21:28 in test_local, checked by hand: 16 A
        self.check("""
class Stop(Exception): pass
def sleep(seconds): raise Stop
time.sleep = sleep
try:
    runpy.run_path(REPO + "/local/shadow.py", run_name="__main__")
except Stop:
    pass
assert ("shadow", "setpoint", 16.0) in stored, stored
assert ("shadow", "charger_limit", 20.0) in stored, stored
assert [w for w in wire if w[0] != "GET"] == [("POST", "https://api.zaptec.com/oauth/token")], wire
""")

    def test_requests_that_change_something_are_refused(self):
        self.check("""
del wire[:]
update = "https://api.zaptec.com/api/chargers/CH/update"
calls = [lambda: requests.post(update, json={"maxChargeCurrent": 32}),
         lambda: requests.Session().request("post", update),
         lambda: requests.put(update), lambda: requests.patch(update), lambda: requests.delete(update),
         lambda: requests.post("https://api.zaptec.com/oauth/token/../../api/chargers/CH/update")]
for call in calls:
    try:
        call()
    except RuntimeError:
        continue
    raise SystemExit("not refused")
assert wire == [], wire
""")

    def test_refuses_the_database_in_the_cloud(self):
        for url in ("https://westeurope-1.azure.cloud2.influxdata.com", "http://localhost.example.com:8086", '""'):
            for program in ("shadow", "pulse-extractor"):
                result = self.run_python(f"import runpy, sys; sys.path.insert(0, REPO + '/local');"
                                         f"runpy.run_path(REPO + '/local/{program}.py', run_name='__main__')", url)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("STOP: influx-url", result.stderr, (url, program))

    def test_field_names_match_ts_extractor(self):
        result = self.run_python("""
import importlib.util, sys
sys.path[:0] = [REPO, REPO + "/local"]
spec = importlib.util.spec_from_file_location("extractor", REPO + "/local/pulse-extractor.py")
extractor = importlib.util.module_from_spec(spec); spec.loader.exec_module(extractor)
import pulse, test_local
values, = pulse.PulseReader().decode(test_local.frame(20.19, None, 22.98, power=5000))
fields = extractor.to_fields(values)
assert fields == {"power": 5000.0, "currentL1": 20.19, "currentL3": 22.98, "voltagePhase1": 230.0,
                  "voltagePhase2": 230.0, "voltagePhase3": 230.0}, fields
source = open(REPO + "/ts-extractor.py").read()
assert all(f"'{name}'" in source for name in extractor.FIELDS.values())
""")
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
