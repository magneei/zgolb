"""The per-minute ZGoLB decision from local readings, with the averages kept in memory (no I/O).

Same rules as charger-control.py: 5-minute averages, budget.py for the math, 6 A when meter data is
missing. New here, because the readings come straight from the meter: implausible readings are dropped.
"""

from collections import deque

import budget

WINDOW_SECONDS = 300
WARMUP_SECONDS = 60
MIN_AMPS = 6
MAX_AMPS = 32
# On IT there is no neutral, so the largest line current cannot exceed the sum of the other two.
# Slack for rounding and earth leakage.
SUM_SLACK_AMPS = 1.0
LOADED_AMPS = 1.0


def implausible(reading):
    """Return why a meter reading cannot be used, or None if it is fine.

    Some meters made for IT send 0 or nothing for L2, the line the car's two modules share. Taken as
    real, that would hide the most loaded line and give far too high a setpoint."""
    values = [reading.get(line) for line in budget.LINES]
    if None in values:
        return "a line is missing"
    if min(values) < 0:
        return "negative current"
    if min(values) == 0 and max(values) > LOADED_AMPS:
        return "a line is exactly 0 while others are loaded"
    if max(values) > sum(values) - max(values) + SUM_SLACK_AMPS:
        return "the lines do not add up"
    return None


class Window:
    """Average of the samples from the last WINDOW_SECONDS, like the InfluxDB query it replaces."""

    def __init__(self):
        self.samples = deque()

    def add(self, now, values):
        self.samples.append((now, values))

    def mean(self, now):
        while self.samples and self.samples[0][0] < now - WINDOW_SECONDS:
            self.samples.popleft()
        if not self.samples:
            return None
        rows = [values for _, values in self.samples]
        return [sum(column) / len(rows) for column in zip(*rows)]


class Decider:
    def __init__(self, config, started):
        self.config = config
        self.started = started
        self.meter = Window()
        self.charger = Window()
        self.rejected = {}

    def add_meter(self, now, reading):
        reason = implausible(reading)
        if reason:
            self.rejected[reason] = self.rejected.get(reason, 0) + 1
        else:
            self.meter.add(now, [reading[line] for line in budget.LINES])

    def decide(self, now, charger_now):
        """Return the setpoint in amps with what it is based on.

        charger_now: Zaptec current per phase now, [ph1, ph2, ph3]. amps is None while there is too
        little history after a start to say anything."""
        self.charger.add(now, charger_now)
        house = self.meter.mean(now)
        charger_avg = self.charger.mean(now)
        result = {"house": house, "charger_avg": charger_avg, "base": None, "modes": None}
        if now - self.started < WARMUP_SECONDS:
            return {**result, "amps": None, "why": "warming up"}
        if house is None:
            return {**result, "amps": MIN_AMPS, "why": "no usable meter data, failsafe"}
        amps, base, modes = budget.charging_budget(
            dict(zip(budget.LINES, house)),
            charger_avg,
            budget.count_phases(charger_avg, budget.ACTIVE_AVG_AMPS),
            budget.count_phases(charger_now, budget.ACTIVE_NOW_AMPS),
            self.config,
        )
        return {**result, "amps": budget.sanitize(amps, MIN_AMPS, MAX_AMPS), "why": "budget",
                "base": base, "modes": modes}
