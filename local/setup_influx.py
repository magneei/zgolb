"""Set up InfluxDB on tomlegi the first time and write config.yaml. Run by install-shadow-tomlegi.sh as root.

Safe to run again: it only does what is missing. Prints no secrets.
"""

import json
import os
import pwd
import re
import secrets
import urllib.request

REPO, CONFIG, ADMIN, API, OWNER = (os.environ[name] for name in ("REPO", "CONFIG", "ADMIN", "API", "OWNER"))


def call(path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Token {token}"
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(urllib.request.Request(API + path, data, headers), timeout=30) as response:
        return json.load(response)


def write(path, text, gid=0, mode=0o600):
    temporary = path + ".new"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chown(temporary, 0, gid)
    os.chmod(temporary, mode)
    os.replace(temporary, path)


if call("/api/v2/setup")["allowed"]:
    login = {"username": "admin", "password": secrets.token_urlsafe(24), "token": secrets.token_urlsafe(48)}
    write(ADMIN, json.dumps(login) + "\n")  # first, so the login is never lost
    # 0 seconds = keep the readings forever
    call("/api/v2/setup", {**login, "org": "charge", "bucket": "zgolb", "retentionPeriodSeconds": 0})
    print("InfluxDB: created the bucket zgolb, which keeps all readings")
elif not os.path.exists(ADMIN):
    raise SystemExit(f"STOP: InfluxDB is already set up, but {ADMIN} is missing")

if os.path.exists(CONFIG):
    print(f"{CONFIG} exists and is kept")
else:
    with open(ADMIN) as f:
        admin = json.load(f)["token"]
    bucket = call("/api/v2/buckets?name=zgolb", token=admin)["buckets"][0]
    # A token that can only read and write this bucket
    resource = {"type": "buckets", "id": bucket["id"], "orgID": bucket["orgID"]}
    token = call("/api/v2/authorizations", {
        "orgID": bucket["orgID"], "description": "zgolb",
        "permissions": [{"action": action, "resource": resource} for action in ("read", "write")],
    }, admin)["token"]
    with open(f"{REPO}/config-local.yaml") as f:
        password = re.search(r"^mqtt-password: *(\S+)", f.read(), re.M).group(1).strip("\"'")
    with open(f"{REPO}/local/config-shadow-example.yaml") as f:
        text = f.read()
    for name, value in (("influx-token", token), ("mqtt-password", password)):
        assert text.count(f"\n{name}: change-me\n") == 1, name
        text = text.replace(f"\n{name}: change-me\n", f"\n{name}: {json.dumps(value)}\n")
    # Only root can change it, and the services, which run as OWNER, can read it
    write(CONFIG, text, pwd.getpwnam(OWNER).pw_gid, 0o640)
    print(f"{CONFIG}: created with a token for this bucket only")
