# Zaptec Go Load Balancer (ZGoLB)

Simple tool to do load balancing of zaptec go charger using tibber pulse as Tibbers load balacing is unfortunately not working very well with smaller main fuses.

ts-extractor.py extracts data from tibber pulse and writes to influx db
charger-control.py controls the actual charger

Update config-example.yaml with real values and store as config.yaml 

## How the budget is calculated (IT grid)

`budget.py` holds the math (no I/O, tested by `python3 -m unittest test_budget`). Every minute
charger-control takes the 5-minute average current per meter line (Tibber Pulse) and per charger phase
(Zaptec), counts how many phases the car uses (phase current above 1 A now, above 0.5 A in the average),
and for each line the car loads requires

    base load + factor x charger current <= current-threshold

where base load = meter line - factor x average charger current. The factors per line, measured at the
cabin on 18.12.2026 (Tesla Model Y on two phases):

| Car charges on | L1 | L2 | L3 | Config |
|---|---|---|---|---|
| 1 phase | 1 | 1 | 0 | `single-phase-lines: [L1, L2]` |
| 2 phases | 1 | √3 (car's N) | 1 | `two-phase-shared-line: L2` |
| 3 phases | 0.577 | 0.577 | 0.577 | `three-phase-line-factor` (old formula, unverified; physically probably 1.0) |

On IT the Zaptec phase numbers do not match the meter lines, so the mapping is config, not Zaptec's
numbering. When the car is idle the budget protects the worst case of 1, 2 and 3 phases, so a car that
starts on two phases does not overload the shared line. The result is clamped to 6-32 A, and missing
meter data sets 6 A. When the charger current steps by 2 A or more, the log shows
`Observed line factors`: the measured amps per charger amp on each line, to check the config against.

## Setup

Fill in `config.yaml` (see above), then run:

    ./install.sh

This creates the `.venv` virtualenv, installs `requirements.txt`, and installs, enables and (re)starts the two systemd services from `systemd/`. The unit files assume the repo is at `/home/magne/src/zgolb` and run as user `magne`; edit them if that differs. Re-run it after upgrading Python or when requirements.txt or the unit files change. For code-only changes: `git pull`, `python3 -m unittest test_budget`, then `sudo systemctl restart zgolb-charger-control zgolb-ts-extractor`.

Logs: `journalctl -u zgolb-ts-extractor -f` / `journalctl -u zgolb-charger-control -f`
