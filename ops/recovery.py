"""Project-local release supervisor. All durable state is private to the host."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid

OPS = Path(__file__).resolve().parent
sys.path.insert(0, str(OPS))
import release_guard as guard

APP, PROD, SOURCE = guard.APP, guard.PROD, guard.SOURCE
require = guard.require
STATE = Path("/var/lib/hongrun-recovery-v5") / APP
SERVICE = "hongrun-website" if APP == "hongrun-ai" else APP
MANAGED = ['zodiac-seal-almanac.html', 'start.sh']
CONFIG = []
CRON = []
VERSIONED = bool(guard.VERSION) and APP != "timehacker"
SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


def store(file, value):
    with tempfile.NamedTemporaryFile(dir=file.parent, mode="w", delete=False) as f:
        json.dump(value, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, file)


def read(file):
    require(file.is_file() and not file.is_symlink(), "missing or aliased recovery metadata")
    return json.loads(file.read_bytes())


def secure(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    s = folder.lstat()
    require(folder.resolve() == folder and s.st_uid == os.geteuid()
            and stat.S_IMODE(s.st_mode) == 0o700, "unsafe recovery directory")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def identity(p):
    if p.is_symlink():
        return ["link", os.readlink(p)]
    if not p.exists():
        return None
    h = hashlib.sha256()
    dev = p.stat().st_dev
    stack = [p]
    while stack:
        q = stack.pop()
        s = q.lstat()
        require(s.st_dev == dev, "mount inside runtime")
        if q.is_symlink():
            value = os.readlink(q)
        elif q.is_dir():
            value = "dir"
            stack.extend(sorted(q.iterdir()))
        else:
            require(q.is_file(), "unexpected runtime file")
            value = digest(q)
        h.update(repr((str(q.relative_to(p)), s.st_mode, s.st_uid, s.st_gid, value)).encode())
    return ["entry", h.hexdigest()]


def runtime():
    return PROD / "standalone" if APP == "timehacker" else guard.live("main")


def marker(path):
    if guard.KIND == "next":
        if APP in ("learning", "chronolife", "hongrun-auth", "timehacker"):
            base = path if APP == "timehacker" else path / "standalone"
            ids = [q for pattern in (".next/BUILD_ID", "*/.next/BUILD_ID", "*/*/.next/BUILD_ID")
                   for q in base.glob(pattern)]
            require(len(ids) == 1 and (ids[0].parent.parent / "server.js").is_file(),
                    "incomplete standalone release")
            f = ids[0]
        else:
            folder = path / "apps/web" if APP == "yijing-flow" else path
            f = folder / ".next/BUILD_ID"
            if APP in ("must-do-list", "yijing-flow"):
                require((folder / "server.js").is_file(), "missing runtime")
            if APP in ("psychelog", "hongrun-ai", "fangxia"):
                require((path / "node_modules").is_dir(), "missing runtime dependencies")
        build = f.read_text().strip()
        require(re.fullmatch(r"[A-Za-z0-9._-]+", build) and build not in (".", "..")
                and (f.parent / "static" / build / "_buildManifest.js").is_file(), "missing build assets")
    else:
        folder = path / "public" if APP == "explainit" else path
        f = folder / (APP + ".html" if APP in ("chronoglobe", "twelve-shichen", "zodiac-seal-almanac")
                      else "index.html")
        if APP == "explainit":
            require((path / "server/server.js").is_file(), "missing API runtime")
        if APP == "chronoglobe":
            require((path / "RELEASE.txt").is_file(), "missing release marker")
    return [str(path), digest(f)]


def paths():
    names = set(MANAGED)
    if APP == "clocks":
        names.update(p.parent.name for p in PROD.glob("*/index.html")
                     if not p.parent.is_symlink() and re.fullmatch("[a-z0-9-]+", p.parent.name) and
                     p.parent.name not in ("backups", "releases", "data", "logs", "uploads"))
    result = {name: PROD / name for name in sorted(names)}
    if APP == "fangxia":
        public = PROD / "public"
        require(not public.is_symlink(), "unexpected public symlink")
        for q in public.glob("*"):
            if q.name not in ("audio", "uploads", "data", "logs") and not q.name.startswith("."):
                result["asset-" + q.name] = q
    for name in CONFIG:
        result["config-" + Path(name).name] = Path(name)
    return result


def link_pin(q):
    target = q.resolve(strict=True)
    allowed = [PROD / "releases", Path("/data/model-releases") / "20261204-validated" / APP,
               SOURCE.parent / (APP + "-releases")]
    if APP == "psychelog":
        allowed.append(PROD.parent / "psychelog-releases")
    require(any(base in target.parents for base in allowed), "unmanaged external link")
    if target.name == ".next":
        mark = target / "BUILD_ID"
    elif (target / "chronolife/.next/BUILD_ID").is_file():
        mark = target / "chronolife/.next/BUILD_ID"
    else:
        mark = target
    return [str(target), target.stat().st_ino, digest(mark) if mark.is_file() else None]


def cron():
    if not CRON:
        return [], []
    proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    require(proc.returncode == 0 or "no crontab for" in proc.stderr, "cannot read cron")
    owned, other = [], []
    end = None
    for line in proc.stdout.splitlines():
        if end:
            owned.append(line)
            if line.strip() == end:
                end = None
        elif any(line.strip() == "# BEGIN " + label for label in CRON):
            end = line.strip().replace("# BEGIN ", "# END ", 1)
            owned.append(line)
        elif any("# " + label in line for label in CRON):
            owned.append(line)
        else:
            other.append(line)
    require(not end, "incomplete managed cron block")
    return owned, other


def state_id():
    return {"marker": marker(runtime()),
            "configs": {n: identity(p) for n, p in paths().items()
                        if n.startswith(("config-", ".env")) or n in ("start.sh", "package.json")},
            "cron": guard.digest(json.dumps(cron()[0]).encode()),
            "links": {n: os.readlink(p) for n, p in paths().items() if p.is_symlink()}}


def copy_entry(source, dest):
    # cp -a preserves ownership, internal links and modes. Never follow a symlink.
    subprocess.run(["cp", "-a", "--", source, dest], check=True)


def arm(catalog=None):
    check_session()
    pending = STATE / "pending"
    require(not os.path.lexists(pending), "unresolved release")
    before = state_id()
    targets = paths()
    if VERSIONED:
        old = guard.live("main")
        require(old.is_dir() and old.name not in ("", ".", ".."), "missing previous runtime")
        if APP == "chronoglobe":
            require(any(x.startswith("release_id=") and len(x) > 11 for x in
                        (old / "RELEASE.txt").read_text().splitlines()), "unknown previous identity")
    size = int(subprocess.check_output(["du", "-scB1", "--"] +
               [str(x) for x in targets.values() if x.exists()]).splitlines()[-1].split()[0]) if targets else 0
    require(guard.space() > size * 2 + guard.RESERVE * 2**20, "insufficient snapshot space")
    with tempfile.TemporaryDirectory(dir=STATE) as temp:
        root = Path(temp) / "snapshot"
        root.mkdir(mode=0o700)
        meta = {"app": APP, "transaction": os.environ["HR_RELEASE_ID"], "before": before,
                "files": {}, "pins": {}, "cron": cron()[0], "created": int(time.time())}
        if catalog:
            archive = Path(catalog)
            require(APP == "timehacker" and archive.parent == PROD / "backups"
                    and re.fullmatch(guard.VERSION, archive.name) and archive.resolve(strict=True) == archive,
                    "wrong catalog backup")
            meta["catalog"] = [str(archive), digest(archive / "catalog.json")]
        for name, p in targets.items():
            require(p.parent.resolve(strict=True) == p.parent, "aliased runtime parent")
            item = identity(p)
            if item is not None:
                if p.is_symlink():
                    meta["pins"][name] = link_pin(p)
                if APP == "explainit" and name == "server" and (p / "server.js").is_symlink():
                    meta["pins"]["server/server.js"] = link_pin(p / "server.js")
                copy_entry(p, root / name)
                require(identity(root / name) == item, "incomplete snapshot")
            meta["files"][name] = item
        require(state_id() == before, "runtime changed during snapshot")
        store(root / "record.json", meta)
        os.rename(root, pending)


def previous(slot):
    require(slot in (STATE / "previous", STATE / "pending") and slot.resolve(strict=True) == slot,
            "unsafe snapshot")
    meta = read(slot / "record.json")
    require(meta["app"] == APP and re.fullmatch("[a-f0-9]{32}", meta["transaction"]), "foreign snapshot")
    expected = paths()
    for name, item in meta["files"].items():
        if APP == "fangxia" and name.startswith("asset-"):
            require(Path(name).name == name and not name.startswith("asset-.")
                    and name[6:] not in ("audio", "data", "uploads", "logs"), "unexpected asset")
        elif name not in expected:
            require(APP == "clocks" and re.fullmatch("[a-z0-9-]+", name)
                    and name not in ("backups", "releases", "uploads", "data", "logs"), "unknown path")
        require(identity(slot / name) == item, "snapshot integrity failure")
    for name, pin in meta["pins"].items():
        require(link_pin(Path(pin[0])) == pin, "rollback dependency changed")
    if VERSIONED:
        old = Path(meta["before"]["marker"][0])
        require(old.parent == guard.location("main")[1] and old.resolve(strict=True) == old and
                marker(old) == meta["before"]["marker"], "unavailable rollback target")
    if "catalog" in meta:
        archive, h = meta["catalog"]
        require(APP == "timehacker" and Path(archive).parent == PROD / "backups"
                and digest(Path(archive) / "catalog.json") == h, "catalog drift")
    return meta


def point(target):
    link, root = guard.location("main")
    require(target.parent == root and target.resolve(strict=True) == target, "invalid version")
    with tempfile.TemporaryDirectory(dir=link.parent) as scratch:
        q = Path(scratch) / "link"
        q.symlink_to(target)
        os.replace(q, link)


def restart():
    def call(*args, cwd=PROD, env=None):
        subprocess.run(args, cwd=cwd, check=True, timeout=100, env=env, stdout=subprocess.DEVNULL)
    if APP == "clocks":
        return
    if APP == "pao":
        call("nginx", "-t")
        call("systemctl", "reload", "nginx")
        return
    if APP == "yijing-flow":
        call("pm2", "startOrReload", PROD / "yijing-flow.config.cjs", "--only", SERVICE,
             "--update-env", env=dict(os.environ, YIJING_FLOW_ENV_FILE=str(PROD / ".env.production")))
    elif APP in ("hongrun-ai", "fangxia", "psychelog", "must-do-list"):
        cfg = SOURCE / "ecosystem.config.cjs" if APP == "must-do-list" else PROD / "ecosystem.config.js"
        extra = ["--env", "production"] if APP == "hongrun-ai" else []
        call("pm2", "startOrReload", cfg, "--only", SERVICE, "--update-env", *extra,
             env=dict(os.environ, PROD_DIR=str(PROD), APP_NAME=SERVICE))
    elif APP in ("pomodoro", "chronoglobe", "twelve-shichen", "zodiac-seal-almanac"):
        if subprocess.run(["pm2", "describe", SERVICE], capture_output=True).returncode == 0:
            call("pm2", "restart", SERVICE)
        else:
            call("pm2", "start", PROD / "start.sh", "--name", SERVICE)
    else:
        if APP == "explainit":
            path = PROD / "server/server.js"
            cwd = PROD
            envfile = PROD / ".env"
        else:
            path = guard.next_dir(PROD).parent / "server.js"
            cwd = path.parent
            envfile = PROD / ".env.production"
        require(path.is_file() and envfile.is_file(), "missing service files")
        subprocess.run(["pm2", "delete", SERVICE], capture_output=True, timeout=45)
        call("bash", "-ec", 'set -a; . "$1"; set +a; export NODE_ENV=production PORT="${PORT:-$5}"; '
             'exec pm2 start "$2" --name "$3" --cwd "$4" --update-env',
             "restore", envfile, path, SERVICE, cwd, str({"learning": 3007, "chronolife": 3000,
             "timehacker": 3008, "hongrun-auth": 3100, "explainit": 3004}[APP]),
             cwd=cwd, env=dict(os.environ, HOSTNAME="127.0.0.1", HOST="127.0.0.1",
                              PUBLIC_DIR=str(PROD / "public")))
    call("pm2", "save")


def verify():
    for attempt in range(5):
        try:
            if APP == "timehacker":
                folder = guard.next_dir(PROD)
                build = (folder / "BUILD_ID").read_text().strip()
                require(re.fullmatch("[a-zA-Z0-9_-]+", build), "invalid build")
                asset = "static/" + build + "/_buildManifest.js"
                guard.same_file(folder, asset, "/_next/" + asset)
                guard.verify_public("main", PROD)
            else:
                p = runtime()
                guard.verify("main", p, guard.anchor("main", p))
            return
        except (OSError, ValueError, KeyError):
            if attempt == 4:
                raise
            time.sleep(2)


def restore(slot, manual=False, catalog=False):
    meta = previous(slot)
    if APP not in ("pao", "clocks"):
        require(shutil.which("pm2") and shutil.which("node"), "missing service tools")
    if manual:
        require(state_id() == meta["after"], "active version changed")
        require("catalog" not in meta or catalog, "review database scope; catalog opt-in required")
    before = meta["before"]
    pairs = paths()
    changes = []
    for name, item in meta["files"].items():
        if APP == "fangxia" and name.startswith("asset-"):
            dest = PROD / "public" / name[6:]
        else:
            dest = pairs.get(name, PROD / name)
        require(dest.parent.resolve(strict=True) == dest.parent, "unexpected destination")
        if identity(dest) != item:
            changes.append((dest, slot / name if item is not None else None))
    if APP in ("clocks", "fangxia"):
        changes.extend((p, None) for k, p in pairs.items() if k not in meta["files"])
    if APP == "pao" and changes:
        require(all(dest == Path(CONFIG[0]) for dest, _ in changes), "invalid PAO change")
    old = Path(before["marker"][0])
    # Validate and stage the whole set before moving a single active entry.
    with contextlib.ExitStack() as stack:
        staged = []
        for dest, src in changes:
            parent = dest.parent if dest.parent != PROD else PROD.parent
            tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=parent, prefix=".revert-")))
            if src:
                copy_entry(src, tmp / "new")
                require(identity(tmp / "new") == identity(src), "staged recovery differs")
            staged.append((dest, tmp, src))
        if "catalog" in meta:
            subprocess.run(["bash", "-ec", 'set -a; . "$1"; set +a; exec pnpm exec tsx '
                            'scripts/release-database.ts restore-catalog "$2"', "restore",
                            PROD / ".env.production", meta["catalog"][0]], cwd=SOURCE, check=True)
        original = runtime() if manual and VERSIONED else None
        prior_cron, _ = cron()
        done = []
        try:
            for dest, tmp, src in staged:
                if os.path.lexists(dest):
                    os.rename(dest, tmp / "old")
                done.append((dest, tmp))
                if src:
                    os.rename(tmp / "new", dest)
            if VERSIONED:
                point(old)
            owned, other = cron()
            if owned != meta["cron"]:
                subprocess.run(["crontab", "-"], input="".join(x + "\n" for x in other + meta["cron"]),
                               text=True, check=True)
            require(state_id() == before, "restored identity mismatch")
            restart()
            verify()
        except BaseException:
            if manual:
                # A failed manual rollback must leave the accepted runtime reachable.
                for dest, tmp in reversed(done):
                    if os.path.lexists(dest):
                        os.rename(dest, tmp / "new")
                    if os.path.lexists(tmp / "old"):
                        os.rename(tmp / "old", dest)
                if CRON:
                    current, others = cron()
                    if current != prior_cron:
                        subprocess.run(["crontab", "-"], input="".join(x + "\n" for x in others + prior_cron),
                                       text=True, check=True)
                if original:
                    point(original)
                restart()
                verify()
            raise
    print("[recovery] restored and verified", APP, meta["transaction"])


def check_session():
    session = read(STATE / "session.json")
    require(session["id"] == os.environ.get("HR_RELEASE_ID") and session["app"] == APP, "session mismatch")
    os.kill(session["pid"], 0)


def accepted():
    check_session()
    pending = STATE / "pending"
    meta = previous(pending)
    require(meta["transaction"] == os.environ["HR_RELEASE_ID"], "snapshot mismatch")
    meta["after"] = state_id()
    store(pending / "record.json", meta)
    store(STATE / "accepted.json", {"id": meta["transaction"]})


def rotate():
    pending, prior = STATE / "pending", STATE / "previous"
    meta = previous(pending)
    require(meta["after"] == state_id(), "changed after acceptance")
    retired = STATE / ("retired-" + meta["transaction"])
    if prior.exists():
        require(prior.resolve() == prior and read(prior / "record.json")["app"] == APP, "unknown prior")
        os.rename(prior, retired)
    try:
        os.rename(pending, prior)
    except BaseException:
        if retired.exists():
            os.rename(retired, prior)
        raise
    if retired.exists():
        if os.environ.get("RELEASE_RETENTION", "apply") == "apply":
            saved = read(retired / "record.json")
            expected = {k for k, v in saved["files"].items() if v is not None}
            require({p.name for p in retired.iterdir()} == expected | {"record.json"}
                    and all(identity(retired / k) == saved["files"][k] for k in expected),
                    "changed prior snapshot; retained for inspection")
            shutil.rmtree(retired)
        else:
            print("[recovery] retention disabled; archived older snapshot", retired.name)


def supervise(entry, args):
    require(os.environ.get("APP_NAME", SERVICE) == SERVICE, "unexpected service name")
    require(entry in (SOURCE / "deploy.sh", SOURCE / "scripts/deploy-and-accept.sh"), "unexpected entry")
    if APP not in ("pao", "clocks"):
        require(shutil.which("pm2") and shutil.which("node"), "missing service tools")
    pending = STATE / "pending"
    require(not os.path.lexists(pending), "pending recovery: inspect before retry")
    require(not (Path("/var/lib/hongrun-runtime-v1") / APP / "pending.tar.gz").exists(),
            "unresolved legacy snapshot")
    tx = uuid.uuid4().hex
    store(STATE / "session.json", dict(id=tx, pid=os.getpid(), app=APP))
    env = dict(os.environ, HR_RELEASE_ID=tx)
    child = subprocess.Popen(["bash", str(entry), *args], env=env)
    def forward(sig, frame):
        child.send_signal(sig)
    for sig in SIGNALS:
        signal.signal(sig, forward)
    rc = child.wait()
    for sig in SIGNALS:
        signal.signal(sig, signal.SIG_IGN)
    if not pending.exists():
        return rc
    receipt = STATE / "accepted.json"
    if receipt.exists() and read(receipt)["id"] == tx:
        rotate()
        return rc
    if APP == "learning" and rc == 0 and env.get("SKIP_POST_DEPLOY_ACCEPTANCE") == "1":
        print("[recovery] acceptance skipped; retaining pending snapshot", tx)
        return 0
    require(previous(pending)["transaction"] == tx, "unexpected pending version")
    restore(pending)
    os.rename(pending, STATE / ("recovered-" + tx))
    return rc or 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("run", "arm", "accept", "check", "rollback", "recover", "inventory"))
    parser.add_argument("args", nargs=argparse.REMAINDER)
    opt = parser.parse_args()
    require(guard.valid_source() and guard.ROOT.resolve(strict=True) == guard.ROOT, "wrong project source")
    # Non-interactive SSH sessions do not necessarily load the host's NVM profile.
    if APP not in ("pao", "clocks") and not shutil.which("pm2"):
        versions = Path.home() / ".nvm/versions/node"
        choices = [p for p in versions.glob("v22.*.*/bin") if (p / "pm2").is_file()
                   and (p / "node").is_file() and re.fullmatch(r"v22[.][0-9]+[.][0-9]+", p.parent.name)]
        if choices:
            folder = max(choices, key=lambda p: tuple(map(int, p.parent.name[1:].split("."))))
            os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")
    if opt.action == "accept":
        accepted()
        return 0
    if opt.action == "arm":
        arm(*opt.args)
        return 0
    if opt.action == "inventory":
        index = guard.STATE / "legacy-v5.json"
        print(json.dumps(read(index)["projects"].get(APP, []) if index.exists() else []))
        for slot in ("previous", "pending"):
            entry = STATE / slot / "record.json"
            print(slot, read(entry)["transaction"] if entry.is_file() else "none")
        return 0
    if opt.action == "check" and not STATE.exists():
        print("No registered transaction; checking active service only")
        print(state_id()["marker"])
        verify()
        return 0
    os.umask(0o077)
    secure(STATE.parent)
    secure(STATE)
    with (STATE / "lock").open("a") as lock, (STATE.parent / "cron.lock").open("a") as cron_lock:
        for handle in [lock] + ([cron_lock] if CRON else []):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not os.path.lexists(STATE / "ui-pending"), "recover interrupted UI exchange first")
        if opt.action == "run":
            return supervise(Path(opt.args[0]).resolve(strict=True), opt.args[1:])
        slot = STATE / ("pending" if opt.action == "recover" else "previous")
        if opt.action == "check":
            verify()
            if (STATE / "pending").exists():
                previous(STATE / "pending")
                print("Pending transaction requires resolution")
            if slot.exists():
                require(previous(slot)["after"] == state_id(), "stale precondition")
                print("Recovery materials validated", APP)
            else:
                print("No registered previous transaction")
            return 0
        require(opt.args and opt.args[0] == previous(slot)["transaction"], "expected transaction ID")
        if opt.action == "rollback":
            require(not (STATE / "pending").exists(), "pending transaction")
        require("catalog" not in previous(slot) or "--restore-catalog" in opt.args, "review catalog recovery first")
        restore(slot, manual=opt.action == "rollback", catalog="--restore-catalog" in opt.args)
        os.rename(slot, STATE / ("recovered-" + opt.args[0]))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("[recovery] stopped:", str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        sys.exit(1)
