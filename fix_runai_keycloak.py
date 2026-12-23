#!/usr/bin/env python3
"""BCM 11 cm-setup-runai 2.5.13 local workaround for self-hosted OIDC 401.
Default is inspection only. Stop any existing wizard before --apply or --run.
--run applies the patch if needed and starts the wizard with the specified config.
Use the current runai realm / runai client secret, never the admin password.
"""
import argparse
import ast
import getpass
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

SOURCE = Path("/cm/local/apps/cm-setup/lib/python3.12/site-packages/cmsetup/plugins/runai/stages/stages.py")
SETUP = Path("/cm/local/apps/cm-setup/bin/cm-runai-setup")
ENV = "RUNAI_OIDC_CLIENT_SECRET"
POST = "        response = session.post(url, data=data)"
INSERT = '''        import os
        if install_type == "self-hosted":
            client_secret = os.environ.get("RUNAI_OIDC_CLIENT_SECRET")
            if not client_secret:
                raise RuntimeError("RUNAI_OIDC_CLIENT_SECRET is missing")
            data["client_secret"] = client_secret

'''

def prepare(source):
    tree = ast.parse(source)
    funcs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
             and n.name == "_get_user_token"]
    if len(funcs) != 1:
        sys.exit("STOP: expected one _get_user_token function.")
    func = funcs[0]
    lines = source.splitlines(keepends=True)
    start, end = func.lineno - 1, func.end_lineno
    body = "".join(lines[start:end])
    if "install_type" not in [a.arg for a in func.args.args + func.args.kwonlyargs] or body.splitlines().count(POST) != 1:
        sys.exit("STOP: unexpected function signature or POST. Review the installed version.")
    if ENV in body or "client_secret" in body:
        if ENV in body and 'data["client_secret"] = client_secret' in body.split(POST)[0]:
            return None
        sys.exit("STOP: existing client_secret handling differs. Review before patching.")
    updated = "".join(lines[:start]) + body.replace(POST, INSERT + POST, 1) + "".join(lines[end:])
    compile(updated, str(SOURCE), "exec")
    return updated

def install(path, original, updated):
    backup = path.with_name(path.name + ".bak-" + str(time.time_ns()))
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / path.name
        shutil.copy2(path, stage)
        stage.write_bytes(updated.encode())
        if path.read_bytes() != original or path.is_symlink():
            sys.exit("STOP: source changed.")
        shutil.copy2(path, backup)
        print("Backup:", backup, flush=True)
        os.replace(stage, path)
    print("PATCH OK", flush=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Patch only")
    mode.add_argument("--run", type=Path, metavar="CONFIG", help="Patch and launch cm-runai-setup -c CONFIG")
    args = parser.parse_args()
    if SOURCE.is_symlink() or not SOURCE.is_file():
        sys.exit(f"STOP: expected a regular file at {SOURCE}")
    original = SOURCE.read_bytes()
    updated = prepare(original.decode())
    print("ALREADY PATCHED" if updated is None else "PATCH AVAILABLE", flush=True)
    if not (args.apply or args.run):
        return
    if os.geteuid() != 0:
        sys.exit("Run as root on the BCM head node.")
    if args.run:
        if not args.run.is_file() or not os.access(SETUP, os.X_OK):
            sys.exit("STOP: check the config path and cm-runai-setup executable.")
        if not sys.stdin.isatty():
            sys.exit("STOP: use an interactive terminal.")
        secret = getpass.getpass("Keycloak runai client secret (hidden): ").strip()
        if not secret:
            sys.exit("STOP: empty secret.")
    if updated is not None:
        install(SOURCE, original, updated)
    if args.run:
        os.execve(SETUP, [str(SETUP), "-c", str(args.run)], {**os.environ, ENV: secret})

if __name__ == "__main__":
    main()
