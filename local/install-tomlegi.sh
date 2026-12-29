#!/usr/bin/env bash
# Set up the log-only ZGoLB on tomlegi, 29.12.2026: a Mosquitto broker for the Tibber Pulse and the
# service zgolb-local-monitor. It cannot control the charger; ZGoLB on rational still does that.
# It does not touch the Pulse, Tailscale, NetworkManager or the firewall.
#
#   sudo bash ~/setup/zgolb/install-tomlegi.sh             install or update
#   sudo bash ~/setup/zgolb/install-tomlegi.sh --bridge DEVICEID HOST
#                                                          forward the Pulse to Tibber. Needs CA.ca, Cert.crt
#                                                          and Priv.key from the Pulse in /etc/mosquitto/tibber
#   sudo bash ~/setup/zgolb/install-tomlegi.sh --check HOST
#                                                          test the three files against Tibber, changes nothing
#   sudo bash ~/setup/zgolb/install-tomlegi.sh --undo      remove everything it added
set -euo pipefail

LAN_IP=192.168.2.168   # tomlegi's address on the cabin network
OWNER=magne
REPO=/home/$OWNER/src/zgolb
STATE=/var/lib/zgolb-local
CONF=/etc/mosquitto/conf.d/zgolb.conf
BRIDGE=/etc/mosquitto/conf.d/zgolb-bridge.conf
PASSWD=/etc/mosquitto/zgolb.passwd
PULSE_PW=/etc/mosquitto/zgolb-pulse-password
CERTS=/etc/mosquitto/tibber
DROPIN=/etc/systemd/system/mosquitto.service.d/zgolb.conf
UNIT=/etc/systemd/system/zgolb-local-monitor.service

usage() { sed -n '6,12p' "$0" | sed 's/^# *//'; }
die() { echo "STOP: $*" >&2; exit 1; }

MODE=install
case "${1:-}" in
    "") [ $# -eq 0 ] || { usage; exit 2; } ;;
    --undo) [ $# -eq 1 ] || { usage; exit 2; }; MODE=undo ;;
    --bridge) [ $# -eq 3 ] || { usage; exit 2; }; MODE=bridge; DEVICE=$2; HOST=$3 ;;
    --check) [ $# -eq 2 ] || { usage; exit 2; }; MODE=check; HOST=$2 ;;
    --help) usage; exit 0 ;;
    *) usage; exit 2 ;;
esac
[ "$(id -u)" -eq 0 ] || die "Run with sudo."
[ "$(hostname)" = tomlegi ] || die "This script is only for tomlegi."
SELF_DIR=$(dirname "$(readlink -f "$0")")
LOG=$SELF_DIR/install-tomlegi.log
exec > >(tee -a "$LOG") 2>&1
echo "=== $(date -Is) $0 $MODE"
cd /
for p in apt apt-get aptitude dpkg; do
    ! pgrep -x "$p" >/dev/null || die "$p is running. Try again later."
done

as_owner() { runuser -u "$OWNER" -- env HOME="/home/$OWNER" "$@"; }
APT=(apt-get -o DPkg::Lock::Timeout=60 -y)

restart_broker() {
    systemctl daemon-reload
    systemctl restart mosquitto
    sleep 2
    systemctl is-active --quiet mosquitto || die "mosquitto did not start: journalctl -u mosquitto -n 30"
}

# Everything that can be tested without logging in as the Pulse. Prints no secrets.
check_certs() {
    local f out
    [[ $HOST =~ ^[a-z0-9.-]+\.amazonaws\.com$ ]] || die "HOST is mqtt_url from the Pulse, without port."
    for f in CA.ca Cert.crt Priv.key; do [ -s "$CERTS/$f" ] || die "$CERTS/$f is missing or empty."; done
    openssl x509 -in "$CERTS/CA.ca" -noout 2>/dev/null || die "CA.ca is not a complete certificate."
    openssl x509 -in "$CERTS/Cert.crt" -noout -checkend 0 >/dev/null 2>&1 || die "Cert.crt is not a complete, valid certificate."
    openssl pkey -in "$CERTS/Priv.key" -passin pass: -noout 2>/dev/null || die "Priv.key is not a complete private key."
    [ "$(openssl x509 -in "$CERTS/Cert.crt" -noout -pubkey)" = "$(openssl pkey -in "$CERTS/Priv.key" -pubout 2>/dev/null)" ] ||
        die "Cert.crt and Priv.key do not belong together."
    # TLS only, no MQTT login, so it does not disconnect the Pulse
    out=$(timeout 20 openssl s_client -connect "$HOST:8883" -servername "$HOST" -verify_hostname "$HOST" -tls1_2 \
        -verify_return_error -no-CApath -no-CAstore -CAfile "$CERTS/CA.ca" -cert "$CERTS/Cert.crt" \
        -key "$CERTS/Priv.key" </dev/null 2>&1) && grep -q "Verify return code: 0 (ok)" <<<"$out" ||
        die "The TLS connection to $HOST failed: $(grep -iE 'error|alert|errno' <<<"$out" | head -3)"
    echo "OK: the files are complete, Cert.crt and Priv.key belong together, and CA.ca matches $HOST."
    echo "Not tested: whether Tibber accepts the login. That shows when the bridge connects."
}

if [ "$MODE" = check ]; then
    check_certs
    exit 0
fi

if [ "$MODE" = undo ]; then
    systemctl disable --now zgolb-local-monitor 2>/dev/null || true
    rm -f "$UNIT" "$CONF" "$BRIDGE" "$PASSWD" "$PULSE_PW" "$DROPIN"
    rmdir "$(dirname "$DROPIN")" 2>/dev/null || true
    systemctl daemon-reload
    if [ -s "$STATE/packages" ]; then
        mapfile -t added < "$STATE/packages"
        "${APT[@]}" purge "${added[@]}"
    elif command -v mosquitto >/dev/null; then
        restart_broker
    fi
    rm -rf "$STATE"
    echo "Done. Left in place: $REPO (with config-local.yaml) and $CERTS, if they exist."
    exit 0
fi

if [ "$MODE" = bridge ]; then
    [ -f "$CONF" ] || die "Install first, without --bridge."
    [[ $DEVICE =~ ^[A-Za-z0-9-]+$ && $DEVICE != tibber-pulse-* ]] || die "DEVICEID is the part after tibber-pulse- in mqtt_topic."
    check_certs
    chown -R root:mosquitto "$CERTS"; chmod 750 "$CERTS"; chmod 640 "$CERTS"/*
    # Tibber allows one connection per device id: nothing else may use the same certificate.
    cat > "$BRIDGE" <<EOF
connection tibber
address $HOST:8883
remote_clientid tibber-pulse-$DEVICE
bridge_cafile $CERTS/CA.ca
bridge_certfile $CERTS/Cert.crt
bridge_keyfile $CERTS/Priv.key
bridge_protocol_version mqttv311
bridge_tls_version tlsv1.2
cleansession true
try_private false
notifications false
restart_timeout 5 60
# The Pulse sends on tibber-pulse-ID/publish here, and Tibber gets it on the topic it gave the Pulse
topic publish out 1 tibber-pulse-$DEVICE/ \$aws/rules/push_to_kinesis/tibber-pulse-$DEVICE/
topic tibber-pulse-$DEVICE/receive in 1
EOF
    restart_broker
    echo "Done. Check that the bridge connects: tail /var/log/mosquitto/mosquitto.log"
    exit 0
fi

# --- install ---
. /etc/os-release
[ "$ID" = debian ] && [ "${VERSION_ID%%.*}" -ge 13 ] || die "Needs Debian 13 or newer."
ip -4 -br addr | grep -qw "$LAN_IP/[0-9]*" || die "$LAN_IP is not on this machine now. Is the cable in?"
if ss -tlnH | awk '{print $4}' | grep -q ':1883$' && ! systemctl is-active --quiet mosquitto; then
    die "Something else listens on port 1883."
fi

# Remember only what this script adds, so --undo removes no more than that
install -d -m 755 "$STATE"
for p in mosquitto python3-venv git; do
    dpkg-query -W -f '${Status}' "$p" 2>/dev/null | grep -q "install ok installed" || echo "$p" >> "$STATE/packages"
done
touch "$STATE/packages"; sort -u -o "$STATE/packages" "$STATE/packages"
"${APT[@]}" update
"${APT[@]}" install --no-install-recommends mosquitto python3-venv git

# Only localhost and the cabin network: the machine has public IPv6 addresses and no firewall
if [ ! -s "$PASSWD" ] || [ ! -s "$PULSE_PW" ] || [ ! -f "$REPO/config-local.yaml" ]; then
    NEW_PW=1
fi
as_owner mkdir -p "/home/$OWNER/src"
if [ -d "$REPO/.git" ]; then
    as_owner git -C "$REPO" pull --ff-only
else
    as_owner git clone https://github.com/magneei/zgolb "$REPO"
fi
[ -x "$REPO/.venv/bin/python" ] || as_owner python3 -m venv "$REPO/.venv"
as_owner "$REPO/.venv/bin/pip" install -q --no-cache-dir -r "$REPO/local/requirements.txt"
(cd "$REPO" && as_owner .venv/bin/python -m unittest test_budget test_local) || die "The tests failed. Nothing was started."

if [ -n "${NEW_PW:-}" ]; then
    # Two random passwords, never printed: one for the Pulse and one for ZGoLB
    umask 077
    [ -s "$PULSE_PW" ] || openssl rand -hex 12 > "$PULSE_PW"
    zgolb_pw=$(openssl rand -hex 24)
    { echo "pulse:$(cat "$PULSE_PW")"; echo "zgolb:$zgolb_pw"; } > "$PASSWD"
    mosquitto_passwd -U "$PASSWD"
    if [ -f "$REPO/config-local.yaml" ]; then
        sed -i "s/^mqtt-password:.*/mqtt-password: $zgolb_pw/" "$REPO/config-local.yaml"
    else
        sed "s/^mqtt-password:.*/mqtt-password: $zgolb_pw/" "$REPO/local/config-local-example.yaml" > "$REPO/config-local.yaml"
    fi
    chown "$OWNER:$OWNER" "$REPO/config-local.yaml"; chmod 600 "$REPO/config-local.yaml"
    umask 022
fi
chown mosquitto:mosquitto "$PASSWD"; chmod 600 "$PASSWD"

cat > "$CONF" <<EOF
# ZGoLB: the Pulse logs in from the cabin network, ZGoLB from localhost
listener 1883 127.0.0.1
listener 1883 $LAN_IP
allow_anonymous false
password_file $PASSWD
persistence false
EOF
# $LAN_IP can come up after the broker at boot, so keep trying
install -d "$(dirname "$DROPIN")"
cat > "$DROPIN" <<EOF
[Unit]
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
Restart=on-failure
RestartSec=10
EOF
install -m 644 "$REPO/local/zgolb-local-monitor.service" "$UNIT"
restart_broker
systemctl enable mosquitto zgolb-local-monitor
systemctl restart zgolb-local-monitor
sleep 3
systemctl is-active --quiet zgolb-local-monitor || die "zgolb-local-monitor did not start: journalctl -u zgolb-local-monitor -n 30"
echo "Listening on 1883:"; ss -tlnH | awk '{print $4}' | grep ':1883$'
echo "Done. Log: journalctl -u zgolb-local-monitor -f"
echo "The Pulse's user name is pulse, and its password is in $PULSE_PW (sudo cat)."
