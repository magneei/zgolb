"""Charging budget math for ZGoLB on a 230 V IT grid (no I/O, so it can be tested).

On IT (three live lines, 230 V between each pair, no neutral) the car's modules ("branches") sit between
two lines. Two things must not be mixed up:

- Zaptec's phase currents are BRANCH currents (one per car module).
- Zaptec's maxChargeCurrent (the setpoint ZGoLB sends) limits the LINE current.

The three configurations, with the line current per branch amp (for the base load) and per setpoint amp
(for the budget). Measured at the cabin (Tibber Pulse vs Zaptec Go "Tomleplassen"):

| Car charges on              | Branch = setpoint / | Line amps per branch amp     | Config                  |
|-----------------------------|---------------------|------------------------------|-------------------------|
| 1 phase (one branch)        | 1                   | 1 on the two lines, 0 else   | single-phase-lines      |
| 2 phases (open delta)       | sqrt(3)             | sqrt(3) shared, 1 the others | two-phase-shared-line   |
| 3 phases (full delta)       | sqrt(3)             | sqrt(3) on all three         |                         |

Open delta, 18.12.2026 (Tesla Model Y, newer PCS, a permanent hardware limit): setpoint 8/11/13/18/20 A
gave Zaptec branch currents 4.55/6.3/7.5/10.35/11.6 A (= setpoint / sqrt(3)); L2 rose 1.71-1.73 A per
branch amp and L1 and L3 0.6-0.9 A. Full delta, 24.10.2026 (2022 Model Y): the 20 A installation limit
gave 11.5 A per branch and Zaptec reported 7.9 kW = 3 x 230 V x 11.5 A.

1 x on lines that also carry heater load is an upper bound: the two currents are not fully in phase,
so the line grows by less. That errs on the safe side.
"""

from math import sqrt

LINES = ("L1", "L2", "L3")

# A phase counts as active above this many amps (idle readings are about 0.03 A)
ACTIVE_NOW_AMPS = 1.0
ACTIVE_AVG_AMPS = 0.5


def line_factors(phases, config):
    """(line amps per Zaptec branch amp, line amps per setpoint amp) for a car on `phases` phases."""
    if phases <= 0:
        zero = {line: 0.0 for line in LINES}
        return zero, zero
    if phases == 1:
        lines = config.get("single-phase-lines", ["L1", "L2"])
        per_branch = {line: 1.0 if line in lines else 0.0 for line in LINES}
        return per_branch, dict(per_branch)
    if phases == 2:
        shared = config.get("two-phase-shared-line", "L2")
        per_branch = {line: sqrt(3) if line == shared else 1.0 for line in LINES}
    else:
        per_branch = {line: sqrt(3) for line in LINES}
    return per_branch, {line: factor / sqrt(3) for line, factor in per_branch.items()}


def count_phases(currents, threshold):
    return sum(1 for current in currents if current is not None and current > threshold)


def charging_budget(house, charger_avg, phases_avg, phases_now, config):
    """Return (setpoint budget in amps as float, base load per line, the phase counts budgeted for).

    house:       5-minute average current per meter line, {"L1": .., "L2": .., "L3": ..}
    charger_avg: 5-minute average Zaptec branch current per phase, [ph1, ph2, ph3]
    phases_avg:  phases the car used during that window (decides what to subtract from the meter)
    phases_now:  phases the car uses right now (decides what to protect). 0 means idle: the car may
                 start on any phase count, so protect the worst case of 1, 2 and 3.

    For each line the car loads: base + (line amps per setpoint amp) x setpoint <= current-threshold.
    """
    threshold = float(config["current-threshold"])
    branch = max(c or 0.0 for c in charger_avg)

    per_branch, _ = line_factors(phases_avg, config)
    base = {line: house[line] - per_branch[line] * branch for line in LINES}

    modes = [phases_now] if phases_now else [1, 2, 3]
    budget = None
    for mode in modes:
        _, per_setpoint = line_factors(mode, config)
        for line, factor in per_setpoint.items():
            if factor > 0:
                allowed = (threshold - base[line]) / factor
                budget = allowed if budget is None else min(budget, allowed)
    return budget, base, modes


def combined_budget(house_avg, charger_avg, house_recent, charger_now, config):
    """The lower of the budget from 5-minute averages and from the last minute.

    Averaging keeps the charger from jumping up and down, but a heater that switches on must bring the
    setpoint down at once, not over five minutes (18.12.2026: lines went to 30 A while the 5-minute
    average still allowed 20 A). So increases follow the 5-minute average, decreases the last minute.
    house_recent: 1-minute average per line (None values: use the 5-minute budget only);
    charger_now: the latest Zaptec branch currents.
    """
    phases_now = count_phases(charger_now, ACTIVE_NOW_AMPS)
    phases_avg = count_phases(charger_avg, ACTIVE_AVG_AMPS)
    slow, base, modes = charging_budget(house_avg, charger_avg, phases_avg, phases_now, config)
    if None in house_recent.values():
        return slow, slow, None, base, modes
    fast, _, _ = charging_budget(house_recent, charger_now, phases_now, phases_now, config)
    return min(slow, fast), slow, fast, base, modes


def sanitize(amps, minimum, maximum):
    return max(minimum, min(maximum, int(amps)))


class StepObserver:
    """Log-only check of the line factors.

    When the Zaptec branch current changes by at least min_step amps between two calls, the change on
    each meter line divided by the change in branch current is that line's factor per branch amp
    (compare with line_factors: about 1.73 on the shared line in 2-phase mode, at most 1 on the others).
    This never changes the budget. Heaters switching in the same minute give noise, so look at several.
    """

    def __init__(self, min_step=2.0):
        self.min_step = min_step
        self.last = None

    def observe(self, house, branch, phases):
        """house: recent per-line meter currents; branch: Zaptec branch current; returns factors or None."""
        previous, self.last = self.last, (house, branch, phases)
        if previous is None or None in house.values():
            return None
        p_house, p_branch, p_phases = previous
        step = branch - p_branch
        if p_phases != phases or abs(step) < self.min_step or None in p_house.values():
            return None
        return {line: round((house[line] - p_house[line]) / step, 2) for line in LINES}
