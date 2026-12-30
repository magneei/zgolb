# Zaptec Go Load Balancer (ZGoLB)

Simple tool to do load balancing of zaptec go charger using tibber pulse as Tibbers load balacing is unfortunately not working very well with smaller main fuses.

ts-extractor.py extracts data from tibber pulse and writes to influx db
charger-control.py controls the actual charger

Update config-example.yaml with real values and store as config.yaml 

## How the budget is calculated (230 V IT grid)

`budget.py` holds the math (no I/O, tested by `python3 -m unittest test_budget`). On IT the car's
modules ("branches") sit between two lines. Zaptec's phase currents are **branch** currents, while
`maxChargeCurrent` limits the **line** current. Every minute charger-control takes the 5-minute
average per meter line (Tibber Pulse) and per Zaptec phase, counts the phases in use (above 1 A now,
above 0.5 A in the average), subtracts the car from each line to get the base load, and picks the
largest setpoint that keeps every line the car loads at or under `current-threshold`.

| Car charges on | Branch current | Line amps per branch amp (L1 / L2 / L3) | Lines per setpoint amp | Config |
|---|---|---|---|---|
| 1 phase | setpoint | 1 / 1 / 0 | 1 / 1 / 0 | `single-phase-lines: [L1, L2]` |
| 2 phases (open delta) | setpoint / √3 | 1 / √3 / 1 | 0.58 / 1 / 0.58 | `two-phase-shared-line: L2` |
| 3 phases (full delta) | setpoint / √3 | √3 / √3 / √3 | 1 / 1 / 1 | |

Measured at the cabin on 18.12.2026 (Tesla Model Y whose newer PCS can only do open delta on 230 V
IT): setpoints 8/11/13/18/20 A gave branch currents 4.55/6.3/7.5/10.35/11.6 A, L2 rose 1.71-1.73 A per
branch amp and L1/L3 0.6-0.9 A. On IT the Zaptec phase numbers do not match the meter lines, so the
mapping is config. When the car is idle the budget protects the worst case of 1, 2 and 3 phases. The
result is clamped to 6-32 A, and missing meter data sets 6 A. When the branch current steps by 2 A or
more, the log shows `Observed line factors` (line amps per branch amp) to check the config against.

## Setup

Fill in `config.yaml` (see above), then run:

    ./install.sh

This creates the `.venv` virtualenv, installs `requirements.txt`, and installs, enables and (re)starts the two systemd services from `systemd/`. The unit files assume the repo is at `/home/magne/src/zgolb` and run as user `magne`; edit them if that differs. Re-run it after upgrading Python or when requirements.txt or the unit files change. For code-only changes: `git pull`, `.venv/bin/python -m unittest test_budget test_retry test_master`, then `sudo systemctl restart zgolb-charger-control zgolb-ts-extractor`.

## When something fails

- InfluxDB Cloud answers 503 about once a day. `retry.py` retries 429/5xx and dropped connections after 1 and 3 seconds. Timeouts and other errors are not retried.
- Any other error ends the script, and systemd restarts it after 15 seconds. The charger keeps its last setpoint meanwhile.
- ts-extractor quits at once on any error, including Tibber closing the connection for a server restart, and quits if no meter data has arrived for 180 seconds.
- charger-control logs the full Zaptec response at startup and then only the fields that changed.

## Local version (in progress, log only)

`local-monitor.py` reads the Tibber Pulse directly through a local MQTT broker, without Tibber's cloud or InfluxDB. It logs what it would set next to what the charger has. **It never changes the charger**; charger-control stays in control.

- `pulse.py` decodes the Pulse's messages (Aidon, Kaifa and Kamstrup, via [amshan](https://github.com/toreamun/amshan)).
- `decision.py` keeps the 5-minute averages in memory and uses the same `budget.py`. Readings that cannot be right are dropped, for example L2 = 0 while L1 and L3 are loaded, which some meters send on IT grids. No usable readings for 5 minutes gives 6 A.
- `local/` has the requirements, example config, systemd unit and `install-tomlegi.sh`, which sets up everything on tomlegi: Mosquitto (on localhost and the cabin network only), the virtualenv, random passwords and the service. `--bridge` forwards the Pulse to Tibber, so the Tibber app and charger-control keep working. `--check` tests the certificate files from the Pulse without changing anything. `--undo` removes it all.

Needs Debian 13 (Python 3.12 or newer). On tomlegi:

    sudo bash ~/setup/zgolb/install-tomlegi.sh

Do not run `install.sh` for this: it installs the services that control the charger.

Replayed with cabin readings from 26.-29.12.2026 (4319 minutes): within 1 A of the setpoint charger-control had within the same minute 97 % of the time, 98 % while charging. It has read the cabin's own Pulse since 29.12.2026.

## Shadow mode on tomlegi (original code, local InfluxDB)

Runs the same `charger-control.py` as on rational, unmodified, against an InfluxDB 2 on the same machine. It calculates and logs, but **cannot change the charger**.

- `local/pulse-extractor.py` replaces `ts-extractor.py`: Pulse -> local MQTT -> InfluxDB, with the same field names.
- `local/shadow.py` starts `charger-control.py` with the call that sets the current replaced by a log line, and refuses every HTTP request that is not a GET or the Zaptec login. It stores `shadow/setpoint` next to `shadow/charger_limit`, the limit the charger actually has.
- `local/local_only.py` stops both programs if `influx-url` is not on this machine, so they never write to the database rational uses. Without `influx-url`, `tsdb.py` uses InfluxDB Cloud as before.
- InfluxDB listens on localhost only, is limited to 300 MB of memory and keeps all readings, about 130 MB a year. Nightly Debian updates do not cover it: run the script again to update it.

`sudo bash ~/src/zgolb/local/install-shadow-tomlegi.sh` installs or updates it, `--undo` removes it but keeps the readings. The services run as the system user `zgolb` with the code in `/opt/zgolb`. The settings are in `/etc/zgolb/config.yaml`, which only root and that user can read (the services start in that folder, so the code still just opens `config.yaml`). Fill in the Zaptec lines there after the first run and run it again.

If InfluxDB stops, charger-control stops too and the charger keeps its last limit.

## Master and standby

tomlegi can control the charger with rational as standby. Both run the same unmodified `charger-control.py` every minute; only what happens to the calculated limit differs.

- `local/master.py` on tomlegi sets the limit. When Zaptec has accepted it, a background thread writes `master/setpoint` to the database rational reads (InfluxDB Cloud), and `/run/zgolb/status.json` for the machine's own watchdog. A failed report never stops or delays the control.
- `standby.py` on rational sends the limit to the charger only if there has been no `master/setpoint` for 5 minutes. When the reports are back, it steps back in its next round. Without any reports it does the same as `charger-control.py` alone. With `ha-webhook` in `config.yaml` it also reports to Home Assistant.
- If tomlegi or the cabin's internet is down, rational gets no meter readings either, since the Pulse goes through tomlegi. The limit then becomes 6 A.
- If only tomlegi's ZGoLB or its InfluxDB stops, rational still gets readings and balances as usual.

Start `standby.py` on rational first, and then, on tomlegi, with `cloud-url` and `cloud-token` in `/etc/zgolb/config.yaml`:

    sudo bash ~/src/zgolb/local/install-shadow-tomlegi.sh --master

`--shadow` gives the control back to rational.

Logs: `journalctl -u zgolb-ts-extractor -f` / `journalctl -u zgolb-charger-control -f`
