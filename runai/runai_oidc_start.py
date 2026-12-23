#!/usr/bin/env python3
"""BCM 11 Run:ai 2.26.81. Check OIDC lookup or start an already patched wizard."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

ROOT = Path("/cm/local/apps/cm-setup")
SETUP = ROOT / "bin/cm-runai-setup"
STAGES = ROOT / "lib/python3.12/site-packages/cmsetup/plugins/runai/stages/stages.py"
ENV = "RUNAI_OIDC_CLIENT_SECRET"
KC = "/opt/keycloak/bin/kcadm.sh"
SERVER = "http://127.0.0.1:8080/auth"
KUBE = "/root/.kube/config-default"
SECRETS = ("runai-backend-keycloakx", "runai-backend-gen-keycloakx")

def stop(msg):
    sys.exit("STOP: " + msg)

def kube(label, *args, data=b""):
    result = subprocess.run(["kubectl", "--kubeconfig", KUBE, "-n", "runai-backend", *args],
                            input=data, capture_output=True, timeout=60)
    if result.returncode:
        reason = next((s for s in ("invalid_grant", "Forbidden", "NotFound", "Unauthorized",
                                    "Permission denied", "Connection refused", "Read-only file system")
                       if s.encode() in result.stderr), "exit " + str(result.returncode))
        stop(label + " (" + reason + ")")
    return result.stdout

def pod(label, *args, data=b""):
    return kube(label, "exec", "-i", "keycloak-0", "-c", "keycloak", "--", *args, data=data)

def admin():
    secrets = [json.loads(kube("Read " + n, "get", "secret", n, "-o", "json")).get("data", {})
               for n in SECRETS]
    def field(keys):
        values = {base64.b64decode(s[k], validate=True) for s in secrets for k in keys if s.get(k)}
        if len(values) != 1:
            for n, s in zip(SECRETS, secrets):
                print(n, "keys:", ", ".join(sorted(s)))
            stop("Missing or ambiguous " + keys[0] + ". Check chart key names.")
        v = values.pop()
        if not v.strip() or any(c in v for c in (b"\n", b"\r", b"\0")):
            stop("Invalid " + keys[0])
        return v
    return field(("KC_BOOTSTRAP_ADMIN_USERNAME", "KEYCLOAK_ADMIN")), field(
        ("KC_BOOTSTRAP_ADMIN_PASSWORD", "KEYCLOAK_ADMIN_PASSWORD"))

def lookup():
    user, password = admin()
    cfg = "/tmp/runai-check-" + uuid.uuid4().hex + ".config"
    def get(resource, *args):
        return json.loads(pod("Keycloak GET " + resource, KC, "get", resource, "--config", cfg,
                              "-r", "runai", *args))
    try:
        pod("Keycloak master login", "sh", "-ec", """
umask 077
IFS= read -r usr
IFS= read -r KC_CLI_PASSWORD
export KC_CLI_PASSWORD
exec "$1" config credentials --config "$2" --server "$3" --realm master --user "$usr"
""", "sh", KC, cfg, SERVER, data=user+b"\n"+password+b"\n")
        print("Keycloak master login OK", flush=True)
        clients = get("clients", "-q", "clientId=runai", "--fields", "id,clientId,publicClient,enabled")
        matches = [c for c in clients if c.get("clientId") == "runai"]
        if len(matches) != 1 or matches[0].get("publicClient") is not False or matches[0].get("enabled") is not True:
            stop("Expected one enabled confidential client runai in realm runai.")
        cid = str(uuid.UUID(matches[0]["id"]))
        secret = get("clients/" + cid + "/client-secret").get("value")
        if not isinstance(secret, str) or not secret.strip().strip("*") or any(c in secret for c in "\r\n\0"):
            stop("Client secret missing or masked.")
        return secret
    finally:
        pod("Remove temporary kcadm config " + cfg, "rm", "-f", cfg)

def active():
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            args = (proc / "cmdline").read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if any(a.split(b"/")[-1] == b"cm-runai-setup" for a in args[:3]):
            stop("cm-runai-setup already running. PID " + proc.name)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Start cm-runai-setup -c after checks")
    parser.add_argument("--config", type=Path, default=Path("/root/cm-runai-setup.conf"))
    args = parser.parse_args()
    os.environ.pop(ENV, None)
    if os.geteuid() or not Path(KUBE).is_file():
        stop("Run on the BCM head node as root with " + KUBE)
    if not args.config.is_file() or not args.config.stat().st_size or not os.access(SETUP, os.X_OK):
        stop("Check setup executable and config file " + str(args.config))
    if args.run and not sys.stdin.isatty():
        stop("Start inside an interactive terminal or screen.")
    code = STAGES.read_text()
    if ENV not in code or not re.search(r"""data\[['"]client_secret['"]\]\s*=\s*client_secret""", code):
        stop("OIDC patch not found in " + str(STAGES))
    active()
    print("Kubernetes context:", kube("Context", "config", "current-context").decode().strip(), flush=True)
    secret = lookup()
    print("OIDC client secret loaded (realm runai, client runai). Token not yet tested.", flush=True)
    if not args.run:
        print("Check only. Use --run to start the wizard.")
        return
    active()
    print("Starting cm-runai-setup -c", args.config, flush=True)
    os.execve(SETUP, [str(SETUP), "-c", str(args.config)], {**os.environ, ENV: secret})

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.TimeoutExpired) as exc:
        stop(type(exc).__name__ + " " + str(getattr(exc, "filename", "") or "") + " during preflight.")
