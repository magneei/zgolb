#!/usr/bin/env python3

import budget
import tsdb
import time
import yaml
import zaptec
from icecream import ic

POWER_MIN_AMPS = 6
POWER_MAX_AMPS = 32

with open("config.yaml") as f:
    config = yaml.load(f, Loader=yaml.FullLoader)

zpauth = zaptec.auth(config["zaptec-user"], config["zaptec-password"])
observer = budget.StepObserver()

while True:
    avg_power = tsdb.avg_measurement("tibber", "power")
    avg_charge = tsdb.avg_measurement("zaptec", "chargepower")

    if avg_charge is None:
        avg_charge = 0

    ic("Average", avg_power, avg_charge)

    zpdata = zaptec.charger_info(config["zaptec-charger-id"], zpauth) or {}
    
    # Log raw API response to see all available fields
    ic("Full Zaptec response:", zpdata)
    
    # Log all relevant charging data
    for field in [
        "TotalChargePower",
        "CurrentPhase1",
        "CurrentPhase2",
        "CurrentPhase3",
        "VoltagePhase1",
        "VoltagePhase2",
        "VoltagePhase3",
        "ActivePhases"
    ]:
        if field in zpdata:
            measurement_name = field.lower().replace("phase", "_l")
            tsdb.insert_ts("zaptec", measurement_name, float(zpdata[field]))


    # Get per-phase current readings
    current_l1 = tsdb.avg_measurement("tibber", "currentL1")
    current_l2 = tsdb.avg_measurement("tibber", "currentL2")
    current_l3 = tsdb.avg_measurement("tibber", "currentL3")
    
    # Get charger phase currents
    charge_l1 = tsdb.avg_measurement("zaptec", "current_l1")
    charge_l2 = tsdb.avg_measurement("zaptec", "current_l2")
    charge_l3 = tsdb.avg_measurement("zaptec", "current_l3")

    # Set to 0 if no charging data
    charge_l1 = charge_l1 if charge_l1 is not None else 0
    charge_l2 = charge_l2 if charge_l2 is not None else 0
    charge_l3 = charge_l3 if charge_l3 is not None else 0

    ic("House currents", current_l1, current_l2, current_l3)
    ic("Charge currents", charge_l1, charge_l2, charge_l3)

    if None not in (current_l1, current_l2, current_l3):  # Make sure we have all phase readings
        house = {"L1": current_l1, "L2": current_l2, "L3": current_l3}
        charger_avg = [charge_l1, charge_l2, charge_l3]
        charger_now = [float(zpdata.get(f"CurrentPhase{n}", 0) or 0) for n in (1, 2, 3)]

        # Budget from the 5-minute averages and from the last minute; the lower one wins, so the
        # charger goes up slowly but comes down within a minute when a heater switches on (budget.py).
        recent = {line: tsdb.avg_measurement("tibber", f"current{line}", minutes=1) for line in budget.LINES}
        charging_budget_amps, slow, fast, base_loads, modes = budget.combined_budget(
            house, charger_avg, recent, charger_now, config)
        ic("Recent house currents", recent, "charger now", charger_now, "ActivePhases", zpdata.get("ActivePhases"))
        ic("Base loads", base_loads, "budgeted for phases", modes)
        ic("Budget 5 min / last minute", slow, fast)
        ic("Calculated amps before sanitizing", charging_budget_amps)

        # Log-only check of how much each line moves per branch amp (compare with config.yaml)
        factors = observer.observe(recent, max(charger_now), budget.count_phases(charger_now, budget.ACTIVE_NOW_AMPS))
        if factors:
            ic("Observed line factors (amps per branch amp)", factors)

        charging_budget_amps = budget.sanitize(charging_budget_amps, POWER_MIN_AMPS, POWER_MAX_AMPS)

        ic("Adjusting amps to budget", charging_budget_amps)
        ic(zaptec.charger_set_amps(config["zaptec-charger-id"], zpauth, charging_budget_amps))
    else:
        ic("Phase current data missing. Setting charging_budget_amps to minimum value for failsafe")
        ic(zaptec.charger_set_amps(config["zaptec-charger-id"], zpauth, POWER_MIN_AMPS))
    time.sleep(60)
