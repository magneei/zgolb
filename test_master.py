"""Tests for tomlegi in control and rational as standby: python -m unittest test_master.

Each test runs the unchanged charger-control.py in its own process, and nothing reaches the network.
"""

import os
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.abspath(__file__))
CONFIG = """influx-url: http://127.0.0.1:8086
influx-token: t
zaptec-user: u
zaptec-password: p
zaptec-charger-id: CH
current-threshold: 25
cloud-url: https://cloud.example
cloud-token: {cloud_token}
ha-webhook: https://ha.example/api/webhook/SECRET
"""
# Fakes the network under requests, the database and the 60-second pause
FAKES = """
import json, os, runpy, sys, threading, time, types
from requests import adapters, exceptions, models
wire, broken, rounds, real_sleep = [], set(), 1, time.sleep
STATE = [{"StateId": i, "ValueAsString": v} for i, v in ((1, "7.34"), (2, "0"), (3, "7.45"), (4, "20"))]
UPDATE = "https://api.zaptec.com/api/chargers/CH/update"
def send(self, request, **kwargs):
    if request.method != "GET" and "oauth" not in request.url:
        wire.append((request.url.split("?")[0], request.body.decode() if isinstance(request.body, bytes) else request.body))
    for host in broken:
        if host in request.url:
            raise exceptions.ConnectTimeout("no answer from " + request.url)
    body = {"expires_in": 3600, "access_token": "x", "Observations": {
        "CurrentPhase1": 1, "CurrentPhase2": 2, "CurrentPhase3": 3, "ChargerMaxCurrent": 4}}
    response = models.Response()
    response.status_code = 204 if "/api/v2/write" in request.url else 200
    response._content = json.dumps(STATE if request.url.endswith("/state") else body).encode()
    response.url = request.url
    return response
adapters.HTTPAdapter.send = send
import yaml
stored, windows = [], []
averages = {("tibber", "currentL1"): 20.19, ("tibber", "currentL2"): 16.26, ("tibber", "currentL3"): 22.98,
            ("zaptec", "current_l1"): 7.34, ("zaptec", "current_l2"): 0.0, ("zaptec", "current_l3"): 7.45}
def average(measurement, field, minutes=5):
    if measurement == "master": windows.append(minutes)
    return averages.get((measurement, field))
sys.modules["tsdb"] = types.SimpleNamespace(
    config=yaml.safe_load(open("config.yaml")), insert_ts=lambda *row: stored.append(row), avg_measurement=average)
class Stop(Exception): pass
def pause(seconds):
    global rounds
    if threading.current_thread() is not threading.main_thread(): return real_sleep(seconds)
    real_sleep(0.3)  # lets the background thread finish
    rounds -= 1
    if not rounds: raise Stop
time.sleep = pause
def run(path):
    sys.path.insert(0, os.path.dirname(os.path.join(REPO, path)))  # as when Python starts the file itself
    try: runpy.run_path(os.path.join(REPO, path), run_name="__main__")
    except Stop: pass
def to(host): return [body for url, body in wire if host in url]
"""


class MasterTest(unittest.TestCase):
    def run_python(self, code, cloud_token="CLOUDSECRET"):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "config.yaml"), "w") as f:
                f.write(CONFIG.format(cloud_token=cloud_token))
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "RUNTIME_DIRECTORY": folder}
            code = f"REPO = {REPO!r}\nimport sys; sys.path.insert(0, REPO)\n" + FAKES + code
            return subprocess.run([sys.executable, "-c", code], cwd=folder, env=env,
                                  capture_output=True, text=True, timeout=60)

    def check(self, code):
        result = self.run_python(code)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output[-3000:])
        self.assertNotIn("SECRET", output)
        return output

    # --- standby.py on rational ---

    def test_standby_sends_nothing_while_tomlegi_reports(self):
        output = self.check("""
averages["master", "setpoint"] = 14.2
run("standby.py")
assert to("zaptec") == [], wire
assert [json.loads(b) for b in to("ha.example")] == [{"mode": "standby", "amps": 16, "master_amps": 14.2}], wire
assert windows == [5], windows
""")
        self.assertIn("STANDBY", output)

    def test_standby_takes_over_and_steps_back(self):
        output = self.check("""
rounds = 4
original = average
def average(measurement, field, minutes=5):
    if measurement == "master": return (10.0, None, None, 10.0)[4 - rounds]
    return original(measurement, field, minutes)
sys.modules["tsdb"].avg_measurement = average
run("standby.py")
assert [json.loads(b) for b in to("zaptec")] == [{"maxChargeCurrent": 16}] * 2, wire
assert [json.loads(b)["mode"] for b in to("ha.example")] == ["standby", "fallback", "fallback", "standby"], wire
""")
        self.assertIn("FALLBACK", output)

    def test_standby_sets_6_amps_without_readings_and_without_tomlegi(self):
        self.check("""
averages.clear()
run("standby.py")
assert [json.loads(b) for b in to("zaptec")] == [{"maxChargeCurrent": 6}], wire
""")

    def test_standby_without_reports_equals_the_original(self):
        self.check("""
run("charger-control.py")
original = list(wire); del wire[:]; rounds = 1
run("standby.py")
assert original and [w for w in wire if "zaptec" in w[0]] == original, wire
""")

    def test_standby_controls_when_home_assistant_is_down(self):
        self.check("""
broken.add("ha.example"); rounds = 3
run("standby.py")
assert len(to("zaptec")) == 3, wire
""")

    def test_standby_stops_when_the_database_fails(self):
        result = self.run_python("""
def average(measurement, field, minutes=5):
    if measurement == "master": raise OSError("database down")
    return averages.get((measurement, field))
sys.modules["tsdb"].avg_measurement = average
try: run("standby.py")
except OSError: assert to("zaptec") == []; sys.exit(7)
""")
        self.assertEqual(result.returncode, 7, result.stderr[-2000:])

    # --- master.py on tomlegi ---

    def test_master_sets_the_same_as_the_original_and_reports(self):
        self.check("""
run("charger-control.py")
original = list(wire); del wire[:]; rounds = 1
run("local/master.py")
assert original == [(UPDATE, '{"maxChargeCurrent": 16}')] and wire[0] == original[0], wire
assert wire[1:] == [("https://cloud.example/api/v2/write", "master setpoint=16.0")], wire
assert ("master", "setpoint", 16.0) in stored
data = json.load(open("status.json"))
assert data["mode"] == "master" and data["amps"] == 16, data
assert abs(data["time"] - time.time()) < 10 and abs(data["heartbeat"] - time.time()) < 10, data
assert os.stat("status.json").st_mode & 0o777 == 0o644
""")

    def test_master_does_not_report_when_zaptec_fails(self):
        self.check("""
broken.add("/update")
try: run("local/master.py")
except exceptions.ConnectTimeout: pass
else: raise SystemExit("should have stopped")
real_sleep(0.3)
assert to("cloud") == [] and not os.path.exists("status.json"), wire
""")

    def test_master_goes_on_when_the_reports_fail(self):
        self.check("""
broken.add("cloud.example"); rounds = 3
run("local/master.py")
assert len(to("zaptec")) == 3, wire
assert json.load(open("status.json"))["heartbeat"] is None
""")

    def test_a_slow_report_does_not_delay_the_control(self):
        output = self.check("""
rounds = 3
fast = adapters.HTTPAdapter.send
def send(self, request, **kwargs):
    if "cloud.example" in request.url: threading.Event().wait(30)
    return fast(self, request, **kwargs)
adapters.HTTPAdapter.send = send
start = time.monotonic()
run("local/master.py")
assert len(to("zaptec")) == 3 and time.monotonic() - start < 5, wire
""")
        self.assertIn("dropped", output)

    def test_check_writes_under_another_name_and_leaves_the_charger_alone(self):
        self.check("""
sys.argv = ["master.py", "--check"]
try: run("local/master.py")
except SystemExit as stop: assert stop.code == 0
assert wire == [("https://cloud.example/api/v2/write", "master_check ok=1")], wire
""")
        output = self.check("""
sys.argv = ["master.py", "--check"]; broken.add("cloud.example")
try: run("local/master.py")
except SystemExit as stop: assert "STOP" in stop.code; print(stop.code)
else: raise AssertionError
assert to("zaptec") == []
""")
        self.assertIn("ConnectTimeout", output)

    def test_master_needs_a_way_to_tell_rational(self):
        for token in ("fill-in", '""'):
            result = self.run_python('run("local/master.py")', token)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("STOP: cloud-token", result.stderr)
            self.assertNotIn("maxChargeCurrent", result.stdout)


if __name__ == "__main__":
    unittest.main()
