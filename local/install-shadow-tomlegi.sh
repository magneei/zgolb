#!/usr/bin/env bash
# 29.12.2026: ZGoLB in shadow mode on tomlegi: the original charger-control.py with a local InfluxDB 2.
# It calculates and logs what it would set. local/shadow.py blocks everything that changes the charger.
# 30.12.2026: --master puts tomlegi in control of the charger. ZGoLB on rational must run standby.py first:
# it steps back while tomlegi reports, and takes over when the reports stop.
# Needs install-tomlegi.sh (the MQTT broker) first.
# It does not touch the Pulse, the bridge to Tibber, Tailscale, NetworkManager or the firewall.
#
#   sudo bash ~/src/zgolb/local/install-shadow-tomlegi.sh            install or update (also InfluxDB),
#                                                                    keeps shadow mode or control as it is
#   sudo bash ~/src/zgolb/local/install-shadow-tomlegi.sh --master   update, and take control of the charger
#   sudo bash ~/src/zgolb/local/install-shadow-tomlegi.sh --shadow   update, and give up the control: rational
#                                                                    takes over after about 5 minutes
#   sudo bash ~/src/zgolb/local/install-shadow-tomlegi.sh --undo     remove everything it added, but keep
#                                                                    the readings in /var/lib/influxdb
set -euo pipefail
umask 022   # the zgolb user must be able to read the code

SERVICE_USER=zgolb              # system user that only runs these services
APP=/opt/zgolb                  # the code they run, owned by root
MQTT_CONF=/home/magne/src/zgolb/config-local.yaml   # from install-tomlegi.sh: the login to the MQTT broker
CONFIG=/etc/zgolb/config.yaml
STATE=/var/lib/zgolb-shadow
# InfluxData Package Signing Key, fingerprint 24C975CBA61A024EE1B631787C3D57159FC2F927
KEYRING=/etc/apt/keyrings/influxdata-archive.asc
LIST=/etc/apt/sources.list.d/influxdata.list
PIN=/etc/apt/preferences.d/influxdata
INFLUX_CONF=/etc/influxdb/config.toml
ADMIN=/etc/influxdb/zgolb-admin.json               # root only: InfluxDB's admin login
DROPIN=/etc/systemd/system/influxdb.service.d/zgolb.conf
UNITS=(zgolb-pulse-extractor zgolb-shadow zgolb-master)
API=http://127.0.0.1:8086

usage() { sed -n '9,15p' "$0" | sed 's/^# *//'; }
die() { echo "STOP: $*" >&2; exit 1; }

MODE=install
case "${1:-}" in
    "") [ $# -eq 0 ] || { usage; exit 2; } ;;
    --undo|--master|--shadow) [ $# -eq 1 ] || { usage; exit 2; }; MODE=${1#--} ;;
    --help) usage; exit 0 ;;
    *) usage; exit 2 ;;
esac
[ "$(id -u)" -eq 0 ] || die "Run with sudo."
[ "$(hostname)" = tomlegi ] || die "This script is only for tomlegi."
LOG=$(dirname "$(readlink -f "$0")")/install-shadow-tomlegi.log
exec > >(tee -a "$LOG") 2>&1
echo "=== $(date -Is) $0 $MODE"
cd /
if [ "$MODE" = shadow ]; then
    # First of all, and before anything that can fail: an update must not stand in the way of giving up the control
    systemctl disable --now zgolb-master 2>/dev/null || true
    ! systemctl is-active --quiet zgolb-master || die "zgolb-master is still running."
    echo "tomlegi no longer controls the charger. rational takes over after about 5 minutes."
fi
for p in apt apt-get aptitude dpkg; do
    ! pgrep -x "$p" >/dev/null || die "$p is running. Try again later."
done

APT=(apt-get -o DPkg::Lock::Timeout=60 -y)

if [ "$MODE" = undo ]; then
    systemctl disable --now "${UNITS[@]}" 2>/dev/null || true
    for u in "${UNITS[@]}"; do rm -f "/etc/systemd/system/$u.service"; done
    if [ -e "$STATE/added-influxdb2" ]; then
        systemctl disable --now influxdb 2>/dev/null || true
        "${APT[@]}" purge influxdb2
        rm -f "$DROPIN" "$LIST" "$PIN" "$KEYRING" "$INFLUX_CONF" "$INFLUX_CONF.defaults" /etc/default/influxdb2
        rmdir "$(dirname "$DROPIN")" 2>/dev/null || true
    fi
    systemctl daemon-reload
    [ ! -e "$CONFIG" ] || { chown root:root "$CONFIG"; chmod 600 "$CONFIG"; }
    ! id "$SERVICE_USER" >/dev/null 2>&1 || userdel "$SERVICE_USER"
    rm -rf "$STATE" "$APP"
    echo "Done. Left in place: the readings in /var/lib/influxdb with their login $ADMIN, and $CONFIG."
    exit 0
fi

# --- checks ---
systemctl is-active --quiet mosquitto || die "mosquitto is not running. Run install-tomlegi.sh first."
[ -s "$MQTT_CONF" ] || die "$MQTT_CONF is missing. Run install-tomlegi.sh first."
if ss -tlnH | awk '{print $4}' | grep -q ':8086$' && ! systemctl is-active --quiet influxdb; then
    die "Something else listens on port 8086."
fi
if [ "$MODE" = master ]; then
    for key in cloud-url cloud-token zaptec-user zaptec-password zaptec-charger-id; do
        grep -E "^$key: *[^ ]" "$CONFIG" 2>/dev/null | grep -qvE ': *"?(fill-in|"$)' ||
            die "Fill in $key in $CONFIG first (sudo vim). Nothing was changed."
    done
fi
[ "$(df --output=avail -BM /var/lib | tail -1 | tr -dc 0-9)" -ge 3000 ] || die "Less than 3 GB free disk."

# --- code and tests, before anything is installed ---
id "$SERVICE_USER" >/dev/null 2>&1 ||
    useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$SERVICE_USER"
if [ -d "$APP/.git" ]; then
    git -C "$APP" pull -q --ff-only
else
    git clone -q https://github.com/magneei/zgolb "$APP"
fi
[ -x "$APP/.venv/bin/python" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --no-cache-dir -r "$APP/local/requirements.txt"
(cd "$APP" && runuser -u "$SERVICE_USER" -- env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest test_budget test_retry test_local test_shadow test_master) ||
    die "The tests failed. Nothing was installed."

if [ "$MODE" = master ]; then
    (cd "$(dirname "$CONFIG")" && runuser -u "$SERVICE_USER" -- env PYTHONDONTWRITEBYTECODE=1 \
        "$APP/.venv/bin/python" "$APP/local/master.py" --check) ||
        die "tomlegi could not write to the database rational reads. Check cloud-url and cloud-token in $CONFIG. Nothing was switched."
fi

# --- InfluxDB from InfluxData's repository, and nothing else from it ---
install -d -m 755 "$STATE" /etc/apt/keyrings /etc/influxdb "$(dirname "$CONFIG")" "$(dirname "$DROPIN")"
dpkg-query -W -f '${Status}' influxdb2 2>/dev/null | grep -q "install ok installed" || touch "$STATE/added-influxdb2"
install -m 644 "$APP/local/influxdata-archive.asc" "$KEYRING"
echo "deb [arch=amd64 signed-by=$KEYRING] https://repos.influxdata.com/debian stable main" > "$LIST"
cat > "$PIN" <<EOF
Package: *
Pin: origin repos.influxdata.com
Pin-Priority: -1

Package: influxdb2
Pin: origin repos.influxdata.com
Pin-Priority: 500
EOF
# Before the package, so that InfluxDB never listens on the network: no firewall, and public IPv6
cat > "$INFLUX_CONF" <<EOF
bolt-path = "/var/lib/influxdb/influxd.bolt"
engine-path = "/var/lib/influxdb/engine"
sqlite-path = "/var/lib/influxdb/influxd.sqlite"
http-bind-address = "127.0.0.1:8086"
reporting-disabled = true
EOF
cat > "$DROPIN" <<EOF
[Unit]
StartLimitIntervalSec=0

[Service]
Environment=GOMEMLIMIT=200MiB
MemoryMax=300M
MemorySwapMax=0
OOMScoreAdjust=500
Nice=10
Restart=always
RestartSec=10
EOF
systemctl daemon-reload
"${APT[@]}" update
"${APT[@]}" install --no-install-recommends curl influxdb2
systemctl enable influxdb
systemctl restart influxdb
for _ in $(seq 60); do curl -sf --max-time 2 "$API/ready" >/dev/null && break; sleep 1; done
curl -sf --max-time 2 "$API/ready" >/dev/null || die "InfluxDB did not start: journalctl -u influxdb -n 30"
[ "$(ss -tlnH | awk '{print $4}' | grep ':8086$')" = 127.0.0.1:8086 ] || {
    systemctl disable --now influxdb; die "InfluxDB listened on more than localhost, so it was stopped."; }

# --- database, tokens and config.yaml. Nothing secret is printed or passed as an argument ---
APP=$APP MQTT_CONF=$MQTT_CONF CONFIG=$CONFIG ADMIN=$ADMIN API=$API "$APP/.venv/bin/python" -I "$APP/local/setup_influx.py"
# Only root can change it, and only root and the services can read it
chown "root:$SERVICE_USER" "$CONFIG"
chmod 640 "$CONFIG"

# --- services ---
for u in "${UNITS[@]}"; do install -m 644 "$APP/local/$u.service" "/etc/systemd/system/$u.service"; done
systemctl daemon-reload
systemctl enable zgolb-pulse-extractor
systemctl restart zgolb-pulse-extractor
# Shadow mode or in control: as asked, otherwise as it was
RUN=zgolb-shadow; OTHER=zgolb-master
if [ "$MODE" = master ] || { [ "$MODE" = install ] && systemctl is-enabled --quiet zgolb-master 2>/dev/null; }; then
    RUN=zgolb-master; OTHER=zgolb-shadow
fi
if grep -qE '^zaptec-(user|password|charger-id): *"?fill-in' "$CONFIG"; then
    systemctl disable --now zgolb-shadow zgolb-master 2>/dev/null || true
    echo "Readings are stored now. Shadow mode has NOT started: fill in the three zaptec lines in"
    echo "$CONFIG (sudo vim) and run this script again."
else
    systemctl disable --now "$OTHER" 2>/dev/null || true
    systemctl enable "$RUN"
    systemctl restart "$RUN"
fi
sleep 5
for u in influxdb "${UNITS[@]}"; do echo "$u: $(systemctl is-active "$u" || true)"; done
echo "Done. Logs: journalctl -u $RUN -f   and   journalctl -u zgolb-pulse-extractor -f"
