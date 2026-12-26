"""Release one site's UI artifact with a guarded, reversible Linux renameat2 exchange."""
from pathlib import Path
import argparse
import ctypes
import fcntl
import hashlib
import json
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ui_target as site

STATE = Path("/var/lib/hongrun-recovery-v5") / site.APP
PENDING = STATE / "ui-pending"
LIVE = site.LIVE


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def fingerprint(root, omit=()):
    digest = hashlib.sha256()
    def record(p):
        rel = str(p.relative_to(root))
        if rel in omit:
            require(p.is_dir() and not p.is_symlink(), "unexpected cache layout")
            return
        info = p.lstat()
        if p.is_symlink():
            value = "link:" + os.readlink(p)
        elif p.is_file():
            with p.open("rb") as f:
                value = hashlib.file_digest(f, "sha256").hexdigest()
        else:
            require(p.is_dir(), "invalid runtime entry")
            value = "dir"
        digest.update(json.dumps([rel, info.st_mode, info.st_uid, info.st_gid, value]).encode())
        if value == "dir":
            for child in sorted(p.iterdir()):
                record(child)
    record(root)
    return digest.hexdigest()


def guard():
    apps = json.loads(subprocess.check_output(["pm2", "jlist"]))
    matches = [a for a in apps if a["name"] == site.APP]
    require(len(matches) == 1, "ambiguous PM2 service")
    app = matches[0]
    m = app["pm2_env"]
    require(m["pm_exec_path"] == str(site.SCRIPT) and m["pm_cwd"] == str(site.CWD)
            and m["status"] == "online" and not m.get("watch", False) and m["exec_mode"] == "fork_mode",
            "unexpected process layout")
    process = Path("/proc") / str(app["pid"])
    values = dict(pair.split(b"=", 1) for pair in (process / "environ").read_bytes().split(b"\0") if b"=" in pair)
    effective = [k.encode() + b"=" + values[k.encode()] for k in sorted(m["env"]) if k.encode() in values]
    settings = [m.get(k) for k in ("env", "args", "node_args", "exec_interpreter", "node_version", "PORT")]
    settings += [str((process / "exe").resolve()), hashlib.sha256(b"\0".join(effective)).hexdigest()]
    if site.RESTART:
        require(str(m["PORT"]) == str(site.PORT) and (process / "exe").resolve() == site.NODE,
                "runtime port or node mismatch")
    configs = set(site.PROTECTED)
    for directory in {site.PROD, site.CWD, LIVE.parent}:
        configs.update(directory.glob(".env*"))
    snapshots = {str(f): fingerprint(f) for f in configs if os.path.lexists(f)}
    for f in configs:
        if f.is_symlink():
            snapshots[str(f) + "/target"] = fingerprint(f.resolve(strict=True))
    return {"files": snapshots, "pm2": hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()}


def identity(entry):
    target = entry.resolve(strict=True)
    require(entry.parent.resolve() == entry.parent, "linked parent")
    if entry.is_symlink():
        require(os.path.isabs(os.readlink(entry)) and os.readlink(entry) == str(target), "noncanonical link")
    return dict(link=os.readlink(entry) if entry.is_symlink() else None,
                digest=fingerprint(target, site.CACHE), version=site.version(target))


def durable(folder):
    fd = os.open(folder, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(file, value):
    with tempfile.NamedTemporaryFile(dir=file.parent, mode="w", delete=False) as tmp:
        json.dump(value, tmp, sort_keys=True)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, file)
    durable(file.parent)


def swap(a, b):
    require(a.lstat().st_dev == b.lstat().st_dev and a.is_symlink() == b.is_symlink(), "layout mismatch")
    exchange = ctypes.CDLL(None, use_errno=True).renameat2
    if exchange(-100, os.fsencode(a), -100, os.fsencode(b), 2):
        raise OSError(ctypes.get_errno(), "atomic exchange failed")
    durable(a.parent)
    durable(b.parent)


def budget():
    s = os.statvfs(STATE)
    require(s.f_bavail * s.f_frsize >= 3456 * 2**20 and s.f_favail > 35000, "disk reserve")


def verify(d, record, active):
    standby = "old" if active == "new" else "new"
    require(identity(LIVE) == record[active] and identity(d / "standby") == record[standby],
            "active artifact or fallback drift")
    require(guard() == record["guard"], "configuration, process or dependencies changed")


def prepare(d, sha, package, checksum):
    budget()
    if os.path.lexists(d):
        require(d.is_dir() and d.resolve() == d and not os.path.lexists(d / "receipt.json")
                and not os.path.lexists(d / "standby") and not LIVE.resolve().is_relative_to(d),
                "release already exists")
        d.rename(d.with_name("incomplete-" + str(time.time_ns())))
    old = identity(LIVE)
    require(old["version"] == site.INITIAL or any(
        (r := json.loads(f.read_text()))["state"] == "live" and r["new"] == old
        for f in STATE.glob("ui-*/receipt.json")), "unknown starting version")
    site.ready(site.PORT, LIVE, old["version"])
    before = guard()
    d.mkdir(mode=0o700)
    site.stage(d, sha, package, checksum)
    other = d / "standby"
    new = identity(other)
    require(old["version"] != new["version"] and LIVE.is_symlink() == other.is_symlink()
            and LIVE.lstat().st_dev == other.lstat().st_dev, "identical build or incompatible slot")
    rec = dict(sha=sha, old=old, new=new, guard=before, state="prepared")
    verify(d, rec, "old")
    write(d / "receipt.json", rec)
    durable(STATE)
    print("prepared", old["version"], "->", new["version"])


def accept(prefix, version):
    print(prefix, version, flush=True)
    require(select.select([sys.stdin], [], [], 240)[0] and
            os.read(sys.stdin.fileno(), 160).strip() == b"ACCEPT " + version.encode(), "missing browser acceptance")


def activate(version):
    if site.RESTART:
        subprocess.run(["pm2", "restart", site.APP], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=45)
    site.ready(site.PORT, LIVE, version)


def finish(d, rec, status):
    write(d / "receipt.json", {**rec, "state": status})
    PENDING.unlink()
    durable(STATE)


def recover(d, rec, source):
    other = "old" if source == "new" else "new"
    current = identity(LIVE)
    if current == rec[other]:
        require(identity(d / "standby") == rec[source], "fallback modified")
        swap(LIVE, d / "standby")
    else:
        require(current == rec[source], "unrecognized active version")
    activate(rec[source]["version"])
    verify(d, rec, source)
    finish(d, rec, "live" if source == "new" else "verified")
    print("restored", rec[source]["version"], flush=True)


def change(d, rec, source):
    target = "new" if source == "old" else "old"
    require(rec["state"] == ("verified" if source == "old" else "live"), "wrong phase")
    budget()
    site.ready(site.PORT, LIVE, rec[source]["version"])
    verify(d, rec, source)
    write(PENDING, dict(sha=rec["sha"], source=source))
    try:
        swap(LIVE, d / "standby")
        activate(rec[target]["version"])
        verify(d, rec, target)
        if target == "new":
            accept("VERIFY", rec[target]["version"])
            site.ready(site.PORT, LIVE, rec[target]["version"])
            verify(d, rec, target)
        finish(d, rec, "live" if target == "new" else "rolled-back")
    except BaseException:
        if PENDING.exists():
            recover(d, rec, source)
        raise
    print("active", rec[target]["version"], "standby", rec[source]["version"])


def run(action, d, sha, package, checksum):
    if action != "recover":
        require(not os.path.lexists(PENDING), "interrupted UI exchange")
    if action == "prepare":
        return prepare(d, sha, package, checksum)
    require(d.resolve(strict=True) == d, "invalid release directory")
    rec = json.loads((d / "receipt.json").read_text())
    require(rec["sha"] == sha, "wrong revision")
    if action == "recover":
        journal = json.loads(PENDING.read_text())
        require(journal["sha"] == sha and journal["source"] in ("old", "new"), "wrong journal")
        return recover(d, rec, journal["source"])
    if action in ("publish", "rollback"):
        return change(d, rec, "old" if action == "publish" else "new")
    active = "new" if rec["state"] == "live" else "old"
    verify(d, rec, active)
    site.ready(site.PORT, LIVE, rec[active]["version"])
    if action == "preview":
        require(active == "old", "already live")
        with site.preview(d / "standby", rec["new"]["version"]):
            accept("PREVIEW", rec["new"]["version"])
        verify(d, rec, "old")
        rec["state"] = "verified"
        write(d / "receipt.json", rec)
    print(rec["state"], "active", rec[active]["version"], "both artifacts and runtime inputs match")


def interrupt(*_):
    raise InterruptedError("release interrupted")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "preview", "publish", "check", "rollback", "recover"])
    parser.add_argument("sha")
    parser.add_argument("--package", type=Path)
    parser.add_argument("--checksum")
    args = parser.parse_args()
    require(os.geteuid() == 0 and re.fullmatch("[a-f0-9]{40}", args.sha), "administrator and full SHA required")
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(STATE.resolve() == STATE and STATE.stat().st_uid == 0 and not STATE.stat().st_mode & 0o077,
            "insecure state")
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not os.path.lexists(STATE / "pending") and
                not (Path("/var/lib/hongrun-runtime-v1") / site.APP / "pending.tar.gz").exists(),
                "unresolved full release")
        run(args.action, STATE / ("ui-" + args.sha), args.sha, args.package, args.checksum)


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, interrupt)
    main()
