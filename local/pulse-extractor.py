#!/usr/bin/env python3
"""Tibber Pulse -> local MQTT broker -> local InfluxDB. Replaces ts-extractor.py on tomlegi.

Writes the same measurement and field names as ts-extractor.py, so charger-control.py runs unchanged.
Any error, or no meter data for 180 seconds, ends the process and systemd starts it again.
"""

import os
import queue
import sys
import time
import traceback

import paho.mqtt.client as mqtt
from influxdb_client import Point, WritePrecision

# The shared modules are in the repo folder. config.yaml is read from the working folder, /etc/zgolb
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import local_only  # first: stops here if the config points at the database in the cloud
import pulse
import retry
import tsdb
import watchdog

WATCHDOG_TIMER = 180
LOG_SECONDS = 600
FIELDS = {
    "active_power_import": "power",
    "voltage_l1": "voltagePhase1",
    "voltage_l2": "voltagePhase2",
    "voltage_l3": "voltagePhase3",
    "current_l1": "currentL1",
    "current_l2": "currentL2",
    "current_l3": "currentL3",
}


def log(*parts):
    print(" ".join(map(str, parts)) + "\n", end="", flush=True)


def to_fields(values):
    """amshan's names -> the field names from Tibber's API. A value the meter does not send is left out."""
    return {field: float(values[key]) for key, field in FIELDS.items() if values.get(key) is not None}


def store(fields, time_ms):
    """One point per reading, with the bucket and measurement charger-control.py reads from."""
    point = Point("tibber").time(time_ms, WritePrecision.MS)
    for field, value in fields.items():
        point = point.field(field, value)
    retry.call(lambda: tsdb.write_api.write(
        bucket="zgolb", org="charge", record=point, write_precision=WritePrecision.MS))


def quit_now(*reason):
    log(*reason)
    os._exit(1)  # sys.exit() would wait for the MQTT and watchdog threads


def main():
    config = local_only.config
    messages = queue.SimpleQueue()

    def on_connect(client, userdata, flags, reason_code, properties):
        log("MQTT connected:", reason_code)
        if not reason_code.is_failure:
            client.subscribe(config["pulse-topic"], qos=1)

    def on_message(client, userdata, message):
        if not message.retain:  # a retained message can be hours old
            messages.put((time.time_ns(), message.payload))

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set(config["mqtt-user"], config["mqtt-password"])
    client.on_connect, client.on_message = on_connect, on_message
    client.on_disconnect = lambda c, u, f, reason_code, p: log("MQTT disconnected:", reason_code)
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(config.get("mqtt-host", "localhost"), config.get("mqtt-port", 1883))
    client.loop_start()

    reader = pulse.PulseReader()
    wd = watchdog.Watchdog(WATCHDOG_TIMER, lambda: quit_now("No meter data for", WATCHDOG_TIMER, "s, quitting"))
    last_ms = stored = 0
    next_log = 0.0
    while True:
        received, payload = messages.get()
        try:
            frames = reader.decode(payload)
        except (ValueError, IndexError) as error:
            log("Could not read a Pulse message:", type(error).__name__, len(payload), "bytes")
            continue
        for values in frames:
            fields = to_fields(values)
            if not fields:
                continue
            # Whole milliseconds take less space, and two readings must not get the same time
            last_ms = max(received // 1_000_000, last_ms + 1)
            store(fields, last_ms)
            wd.reset()
            stored += 1
            if time.monotonic() >= next_log:
                next_log = time.monotonic() + LOG_SECONDS
                log("Stored", stored, "readings since start, last:", fields)


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        traceback.print_exc()
        quit_now("Error, quitting")
