"""Charging budget math for ZGoLB on an IT grid (no I/O, so it can be tested).

How much current each meter line carries per amp of charger (module) current, measured at the cabin
(Tibber Pulse vs Zaptec Go "Tomleplassen"):

- 1 phase: the car's single module sits between two lines, so its full current flows in both
  (single-phase-lines, default L1 and L2) and nothing in the third.
- 2 phases: the car's N conductor sits on one line (two-phase-shared-line, default L2) and its two
  modules between that line and each of the other two, each at 230 V. The shared line carries the
  vector sum of two currents 60 degrees apart, sqrt(3) x the module current; the other two carry 1 x.
  Measured 18.12.2026: L2 rose 1.71-1.73 A per amp, L1 and L3 0.6-0.9 A per amp.
- 3 phases: three-phase-line-factor, default 1/sqrt(3) as the code has always used (budget =
  (threshold - base) x sqrt(3)). NOT verified against the meter: physically, three modules in star with a
  floating neutral on a 230 V IT grid should load each line with 1 x the module current, which would make
  the right value 1.0. Set it to 1.0 in config.yaml once a 3-phase charge confirms it.

Factors of 1 on lines that also carry other (heater) load are an upper bound: the two currents are not
fully in phase, so the line grows by less than the car current. That errs on the safe side.
"""

from math import sqrt

LINES = ("L1", "L2", "L3")

# A phase counts as active above this many amps (idle readings are about 0.03 A)
ACTIVE_NOW_AMPS = 1.0
ACTIVE_AVG_AMPS = 0.5


def line_factors(phases, config):
    """Amps on each meter line per amp of charger current, for a car charging on `phases` phases."""
    if phases <= 0:
        return {line: 0.0 for line in LINES}
    if phases == 1:
        lines = config.get("single-phase-lines", ["L1", "L2"])
        return {line: 1.0 if line in lines else 0.0 for line in LINES}
    if phases == 2:
        shared = config.get("two-phase-shared-line", "L2")
        return {line: sqrt(3) if line == shared else 1.0 for line in LINES}
    factor = float(config.get("three-phase-line-factor", 1 / sqrt(3)))
    return {line: factor for line in LINES}


def count_phases(currents, threshold):
    return sum(1 for current in currents if current is not None and current > threshold)


def charging_budget(house, charger_avg, phases_avg, phases_now, config):
    """Return (budget in amps as float, base load per line, the phase counts budgeted for).

    house:       5-minute average current per meter line, {"L1": .., "L2": .., "L3": ..}
    charger_avg: 5-minute average charger current per Zaptec phase, [ph1, ph2, ph3]
    phases_avg:  phases the car used during that window (decides what to subtract from the meter)
    phases_now:  phases the car uses right now (decides what to protect). 0 means idle: the car may
                 start on any phase count, so protect the worst case of 1, 2 and 3.

    For each line the car uses: base + factor x budget <= current-threshold.
    """
    threshold = float(config["current-threshold"])
    charge = max(c or 0.0 for c in charger_avg)

    subtract = line_factors(phases_avg, config)
    base = {line: house[line] - subtract[line] * charge for line in LINES}

    modes = [phases_now] if phases_now else [1, 2, 3]
    budget = None
    for mode in modes:
        for line, factor in line_factors(mode, config).items():
            if factor > 0:
                allowed = (threshold - base[line]) / factor
                budget = allowed if budget is None else min(budget, allowed)
    return budget, base, modes


def sanitize(amps, minimum, maximum):
    return max(minimum, min(maximum, int(amps)))


class StepObserver:
    """Log-only auto-detection of the line factors.

    When the charger current changes by at least min_step amps between two calls, the change on each
    meter line divided by the change in charger current is that line's factor. A line near sqrt(3)
    is the shared line in 2-phase mode. This never changes the budget: compare its log lines with
    config.yaml. Heaters switching in the same minute give noise, so look at several steps.
    """

    def __init__(self, min_step=2.0):
        self.min_step = min_step
        self.last = None

    def observe(self, house, charge, phases):
        """house: recent per-line meter currents; charge: charger current; returns factors or None."""
        previous, self.last = self.last, (house, charge, phases)
        if previous is None or None in house.values():
            return None
        p_house, p_charge, p_phases = previous
        step = charge - p_charge
        if p_phases != phases or abs(step) < self.min_step or None in p_house.values():
            return None
        return {line: round((house[line] - p_house[line]) / step, 2) for line in LINES}
