#!/usr/bin/env python3
"""Log-only ZGoLB for tomlegi: reads the Tibber Pulse from a local MQTT broker and logs what it would set.

It never changes the charger: ZGoLB on rational is in control. Each minute it logs its own setpoint next
to the one the charger has, so the two can be compared. Without Zaptec settings in config-local.yaml it
only logs the meter averages.
"""

import queue
import sys
import time

import paho.mqtt.client as mqtt
import requests
import yaml

import decision
import pulse

CYCLE_SECONDS = 60


def log(*parts):
    # One write per line: the MQTT thread logs too
    print(" ".join(map(str, parts)) + "\n", end="", flush=True)


def amps(values):
    if values is None:
        return "-"
    return "/".join("-" if value is None else f"{value:.1f}" for value in values)


def connect(config, messages):
    """Subscribe to the Pulse in a background thread that reconnects by itself."""
    def on_connect(client, userdata, flags, reason_code, properties):
        log("MQTT connected:", reason_code)
        if not reason_code.is_failure:
            client.subscribe(config["pulse-topic"], qos=1)

    def on_disconnect(client, userdata, flags, reason_code, properties):
        log("MQTT disconnected:", reason_code)

    def on_message(client, userdata, message):
        if not message.retain:  # a retained message can be hours old
            messages.put((time.monotonic(), message.payload))

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if config.get("mqtt-user"):
        client.username_pw_set(config["mqtt-user"], config["mqtt-password"])
    client.on_connect, client.on_disconnect, client.on_message = on_connect, on_disconnect, on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(config.get("mqtt-host", "localhost"), config.get("mqtt-port", 1883))
    client.loop_start()


class Charger:
    """Reads (only reads) the charger from the Zaptec API. Errors give None and are tried again next time."""

    def __init__(self, config):
        self.config = config
        self.auth = None

    def read(self):
        """Return (current per phase, setpoint now), or None."""
        try:
            import zaptec  # fetches the API constants when imported
            if self.auth is None:
                self.auth = zaptec.auth(self.config["zaptec-user"], self.config["zaptec-password"])
            data = zaptec.charger_info(self.config["zaptec-charger-id"], self.auth)
            if not data:
                return None
            return ([float(data.get(f"CurrentPhase{n}") or 0) for n in (1, 2, 3)],
                    float(data.get("ChargerMaxCurrent") or 0))
        except (requests.RequestException, KeyError, ValueError) as error:
            # Only the type: the text can hold the charger id
            log("Could not read the charger:", type(error).__name__)
            return None


def main():
    with open("config-local.yaml") as f:
        config = yaml.safe_load(f)
    messages = queue.SimpleQueue()
    connect(config, messages)
    reader = pulse.PulseReader()
    decider = decision.Decider(config, time.monotonic())
    charger = Charger(config) if config.get("zaptec-user") else None
    if charger is None:
        log("No Zaptec settings: logging the meter only")

    while True:
        time.sleep(CYCLE_SECONDS)
        received = readings = 0
        while not messages.empty():
            when, payload = messages.get()
            received += 1
            try:
                for reading in reader.read(payload):
                    readings += 1
                    decider.add_meter(when, reading)
            except (ValueError, IndexError) as error:
                log("Could not read a Pulse message:", type(error).__name__, len(payload), "bytes")
        log(f"Pulse: {received} messages, {readings} current readings, rejected since start:",
            decider.rejected or "none")

        now = time.monotonic()
        state = charger.read() if charger else None
        if state is None:
            log("Meter average L1/L2/L3", amps(decider.meter.mean(now)), "A, no charger data")
            continue
        charger_now, setpoint = state
        result = decider.decide(now, charger_now)
        base = result["base"]
        log(f"WOULD SET {result['amps']} A, charger has {setpoint:g} A ({result['why']})",
            "| meter", amps(result["house"]), "| car now", amps(charger_now),
            "avg", amps(result["charger_avg"]), "| base", amps(base and base.values()),
            "| phases", result["modes"])


if __name__ == "__main__":
    sys.exit(main())
