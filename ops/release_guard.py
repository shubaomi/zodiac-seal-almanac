"""Deployment-local retention. Run only from the owning deploy script under its lock."""
import subprocess
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

APP, HOST, KIND, CACHE, RESERVE = ('zodiac-seal-almanac', 'shengxiao.hihongrun.com', 'static', (), 256)
ROOT = Path("/data/prod")
PROD = ROOT / APP
SOURCE = Path(__file__).resolve().parents[1]
STATE = Path("/var/lib/hongrun-releases")
GIB = 1 << 30
MODE = os.environ.get("RELEASE_RETENTION", "apply")
VERSION = r""


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stamp(path):
    s = path.lstat()
    return [s.st_dev, s.st_ino, s.st_mode, s.st_mtime_ns, s.st_ctime_ns]


def space():
    return shutil.disk_usage(ROOT).free


def valid_source():
    if APP == "yijing-flow":
        return bool(re.fullmatch(r"/data/build/yijing-flow-[0-9a-f]{40}", str(SOURCE)))
    return SOURCE == Path("/data/claude_project") / ("Pomodoro" if APP == "pomodoro" else APP)


def location(lane):
    if lane in ("originals", "long-comics"):
        require(APP == "fairytale", "foreign lane")
        return PROD / lane / "current", PROD / lane / "releases"
    require(lane == "main", "unknown lane")
    if APP == "psychelog":
        return PROD, ROOT / "psychelog-releases"
    if APP == "timehacker":
        return PROD / ".standalone-previous", PROD / "releases"
    if not VERSION:
        return PROD, None
    return PROD / "current", PROD / "releases"


def physical(path):
    require(path.resolve(strict=True) == path and path.is_dir(), "aliased or absent directory")
    return path


def live(lane):
    link, releases = location(lane)
    if releases is None:
        return physical(link)
    require(link.is_symlink(), "missing release pointer")
    path = link.resolve(strict=True)
    require(path.parent == physical(releases), "unexpected release parent")
    return physical(path)


def check_lock():
    import fcntl
    require(os.path.samestat(os.fstat(7), (SOURCE / "ops").stat()), "missing deployment lock")
    fcntl.flock(7, fcntl.LOCK_EX | fcntl.LOCK_NB)


def token():
    return [os.getppid(), str(SOURCE), stamp(Path(__file__)), APP, MODE]


def begin(lanes):
    check_lock()
    require(MODE in ("off", "dry-run", "apply"), "unknown retention mode")
    require(valid_source() and ROOT.resolve(strict=True) == ROOT, "unexpected source")
    require(not PROD.is_symlink() or APP == "psychelog", "unsafe deployment root")
    free = space()
    minimum = max(RESERVE * (1 << 20), int(os.environ.get("DEPLOY_RESERVE_MIB", "0")) << 20)
    print(f"[space] free={free >> 20} MiB reserve={minimum >> 20} MiB"
          + (" below 10 GiB target" if free < 10 * GIB else ""), file=sys.stderr)
    require(free >= minimum, "insufficient build headroom; no pre-emptive cleanup")
    prior = {}
    for lane in lanes:
        link, _ = location(lane)
        prior[lane] = str(link.resolve(strict=True)) if link.is_symlink() else None
    existing = {}
    for part in CACHE:
        p = SOURCE / part
        if os.path.lexists(p):
            physical(p)
            existing[part] = stamp(p)
            try:
                existing[part].append(fingerprint(p))
            except (OSError, ValueError, RuntimeError):
                existing[part].append(None)
    data = dict(owner=token(), prior=prior, existing=existing, started=time.time_ns(), free=free)
    if APP == "fairytale" and lanes == ["main"]:
        data["stage"] = os.environ.get("FAIRYTALE_GUOXUE_STAGE")
    print(base64.urlsafe_b64encode(json.dumps(data).encode()).decode())


class SameOrigin(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require(urlsplit(newurl).netloc == HOST and urlsplit(newurl).scheme == "https", "foreign redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def get(path, expected=200):
    require(path.startswith("/") and not path.startswith("//"), "bad probe")
    req = Request("https://" + HOST + path, headers={"Cache-Control": "no-cache", "Accept-Encoding": "identity"})
    try:
        response = build_opener(SameOrigin()).open(req, timeout=10)
    except HTTPError as exc:
        if expected != 200 and exc.code == expected:
            exc.close()
            return b""
        raise
    with response:
        require(response.status == expected, "wrong public status")
        data = response.read(16 * 1024 * 1024 + 1)
        require(0 < len(data) <= 16 * 1024 * 1024, "invalid response size")
        return data


def same_file(folder, relative, url):
    p = folder / relative
    require(folder in p.resolve(strict=True).parents and p.is_file(), "invalid asset path")
    require(digest(get(url)) == digest(p.read_bytes()), "public file differs")


def verify_fairytale(lane, path):
    if lane == "main":
        same_file(path, "health.json", "/health.json")
        same_file(path, "index.html", "/")
        get("/guoxue/api/catalog", 401)
    elif lane == "originals":
        require(json.loads(get("/originals/health"))["commit"] ==
                json.loads((path / "manifest.json").read_bytes())["commit"], "wrong originals version")
        get("/originals/")
    else:
        catalog = json.loads(get("/long-comics/api/catalog"))
        require(catalog["manifestSha256"] == digest((path / "manifest.json").read_bytes()), "wrong reader")
        require([b["id"] for b in catalog["books"] if not b["locked"]] == ["oz"], "changed access")
        for book in catalog["books"]:
            require(re.fullmatch(r"[a-z0-9-]+", book["id"]), "invalid book id")
            get("/long-comics/api/books/" + book["id"], 401 if book["locked"] else 200)


def health():
    body = json.loads(get("/api/health"))
    if APP == "hongrun-auth":
        require(body.get("success") is True and body["data"].get("database") == "ok"
                and body["data"].get("status") == "ok", "auth database unavailable")
        return
    require(isinstance(body, dict) and body and body.get("ok") is not False and
            body.get("status") not in ("error", "failed", "unhealthy"), "unhealthy")


def verify_public(lane, path):
    if APP == "fairytale":
        return verify_fairytale(lane, path)
    if APP == "hongrun-auth":
        response = json.loads(get("/.well-known/jwks.json"))
        keys = response.get("data", {}).get("keys")
        require(response.get("success") is True and isinstance(keys, list) and keys
                and all(isinstance(k, dict) and k.get("kid") for k in keys), "no public keys")
        health()
    elif KIND == "static":
        filename = APP + ".html" if APP in ("twelve-shichen", "zodiac-seal-almanac", "chronoglobe") else "index.html"
        folder = path / "public" if APP == "explainit" else path
        if APP == "explainit":
            if folder.is_symlink():
                actual = folder.resolve(strict=True)
                require(actual.parent == physical(PROD / "releases"), "foreign public release")
                folder = actual
            health()
        same_file(folder, filename, "/")
        if APP == "clocks":
            for page in sorted(folder.glob("*/index.html")):
                slug = page.parent.name
                require(re.fullmatch("[a-z0-9-]+", slug) and not page.parent.is_symlink(),
                        "unexpected clock route")
                same_file(folder, slug + "/index.html", "/" + slug + "/")
        if APP == "pao":
            same_file(path, filename, "/poker/settings")
        if APP == "chronoglobe":
            same_file(path, "RELEASE.txt", "/RELEASE.txt")
        for asset in re.findall(r'''['"](?:\./|/)?(assets/[\w./-]+\.(?:css|js|svg|webp))['"]''',
                                (folder / filename).read_text())[:4]:
            same_file(folder, asset, "/" + asset)
    else:
        if APP in ("yijing-flow", "hongrun-ai"):
            health()
        html = get("/login" if APP == "psychelog" else "/").decode()
        assets = sorted(set(re.findall(r'/_next/static/[\w./-]+\.(?:js|css)', html)))
        require(assets, "missing public build assets")
        build = next_dir(path)
        require(all((build / a.removeprefix("/_next/")).is_file() for a in assets), "wrong public assets")
        for a in {assets[0], assets[-1]}:
            same_file(build, a.removeprefix("/_next/"), a)

def fingerprint(path):
    """Use lstat throughout. Never traverse a mount, secret, or runtime link."""
    physical(path)
    h = hashlib.sha256()
    dev = path.stat().st_dev
    stack = [path]
    while stack:
        p = stack.pop()
        s = p.lstat()
        require(s.st_dev == dev and not os.path.ismount(p), "mount boundary")
        require(p.name not in ("private", "backups", "uploads", "logs", ".git")
                and not (p.name in ("runtime", "shared", "data") and "node_modules" not in p.parts and p.parent == path)
                and not p.name.startswith(".env") and not p.name.endswith((".sqlite", ".db", ".sql.gz", ".pem", ".key")),
                "persistent content")
        if stat.S_ISDIR(s.st_mode):
            stack.extend(sorted(p.iterdir()))
        elif stat.S_ISLNK(s.st_mode):
            require(path in p.resolve().parents, "external symlink")
        else:
            require(stat.S_ISREG(s.st_mode), "special file")
        h.update(repr((str(p.relative_to(path)), s.st_dev, s.st_ino, s.st_mode, s.st_size,
                       s.st_mtime_ns, s.st_ctime_ns)).encode("utf8", "surrogateescape"))
    return h.hexdigest()


def referenced(path):
    needle = os.fsencode(path)
    if needle in Path("/proc/self/mountinfo").read_bytes():
        return True
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            for name in ("cmdline", "environ", "maps"):
                if needle in (proc / name).read_bytes():
                    return True
            for link in [proc / "cwd", proc / "exe", *(proc / "fd").iterdir()]:
                try:
                    if needle in os.fsencode(os.readlink(link)):
                        return True
                except FileNotFoundError:
                    pass
        except (FileNotFoundError, ProcessLookupError):
            continue
    configs = [Path("/root/.pm2/dump.pm2"), Path("/root/.pm2/dump.pm2.bak"), Path("/etc/crontab")]
    for folder in ("/etc/nginx", "/etc/systemd/system", "/etc/cron.d", "/var/spool/cron/crontabs", "/data/backups"):
        configs.extend(f for f in Path(folder).rglob("*") if folder != "/data/backups" or f.name == "rollback.sh")
    if any(f.is_file() and needle in f.read_bytes() for f in configs):
        return True
    # Include nested product links (including links to the candidate's children).
    for base in (ROOT, Path("/data/model-releases")):
        if not base.exists():
            continue
        for folder, dirs, files in os.walk(base, onerror=raise_error):
            here = Path(folder)
            for name in dirs + files:
                link = here / name
                if link.is_symlink() and path not in link.parents:
                    target = link.resolve()
                    if target == path or path in target.parents:
                        return True
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".next", "media", "books", "assets", "logs")
                       and here / d != path]
    return False


def raise_error(exc):
    raise exc


def statefile(lane):
    return STATE / (APP + "." + lane + ".v2.json")


def load(lane):
    f = statefile(lane)
    require(STATE.resolve() == STATE and not f.is_symlink(), "unsafe registry path")
    if STATE.exists():
        s = STATE.stat()
        require(s.st_uid == os.geteuid() and not s.st_mode & 0o022, "unsafe registry owner")
    if not f.exists():
        return {"history": {}, "cache": {}, "runs": []}
    data = json.loads(f.read_bytes())
    require(isinstance(data["history"], dict) and all(re.fullmatch(VERSION, k) for k in data["history"]),
            "invalid ledger")
    return data


def store(lane, data):
    STATE.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=STATE, mode="w", delete=False) as tmp:
        json.dump(data, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, statefile(lane))


def protected_releases(lane, history, previous):
    link, root = location(lane)
    keep = set(list(history)[-3:])
    keep.add(live(lane).name)
    if previous:
        keep.add(Path(previous).name)
    for alias in (link.parent / "previous", link.parent / ".standalone-previous"):
        if alias.is_symlink():
            keep.add(alias.resolve(strict=True).name)
    if APP == "fairytale":
        # A combined site rollback may cross lanes. Reserve the versions it needs.
        other = set(keep)
        for part in ("main", "originals", "long-comics"):
            if part != lane:
                other.update(list(load(part)["history"])[-3:])
            pointer, _ = location(part)
            if pointer.is_symlink():
                other.add(pointer.resolve(strict=True).name)
        for release in other:
            for backup in (PROD / "backups" / release, PROD / "backups" / ("long-comics-" + release)):
                for ref in backup.glob("prev*"):
                    if ref.is_file() and ref.stat().st_size < 16384:
                        keep.update(re.findall(VERSION, ref.read_text()))
        keep.update(other)
    # Only recent or active release records confer protection. Do not follow
    # their whole historical chain or every version would live forever.
    if root is not None:
        for name in tuple(keep):
            require(Path(name).name == name and name not in ("", ".", ".."), "bad version")
            for record in (root / name / "ROLLBACK_TARGET", root / name / "previous-target.txt",
                           PROD / "backups" / name / "previous-target.txt",
                           Path("/data/backups") / APP / name / "previous-target.txt"):
                if not os.path.lexists(record):
                    continue
                require(record.resolve(strict=True) == record and record.is_file()
                        and record.stat().st_size < 4096, "unsafe rollback reference")
                value = record.read_text().strip()
                if not value:
                    continue
                target = Path(value)
                if not target.is_absolute():
                    target = (root if len(target.parts) == 1 else root.parent) / target
                require(target.parent == root and target.name not in (".", ".."), "foreign rollback target")
                keep.add(target.name)
        recovery = Path("/var/lib/hongrun-recovery-v5") / APP
        for slot in ("previous", "pending"):
            f = recovery / slot / "record.json"
            if f.exists():
                require(f.resolve(strict=True) == f, "aliased recovery record")
                snapshot = json.loads(f.read_bytes())
                require(snapshot["app"] == APP, "foreign recovery record")
                old = Path(snapshot["before"]["marker"][0])
                if old.parent == root:
                    keep.add(old.name)
    return keep


def parts(lane, target):
    if APP == "psychelog":
        return [target / "node_modules", target / ".next"]
    return [target]


def identity(lane, target):
    physical(target)
    return [target.stat().st_ino, *[fingerprint(x) for x in parts(lane, target)]]


def workspace(ticket, previous_cache):
    for part in CACHE:
        p = SOURCE / part
        if not p.is_dir() or (part == "node_modules" and os.environ.get("CLEAN_BUILD_DEPS") == "0"):
            continue
        try:
            physical(p)
            prior = ticket["existing"].get(part)
            # Unknown pre-existing directories are never adopted by timestamp.
            if prior and prior[:2] == stamp(p)[:2] and previous_cache.get(part) != prior:
                continue
            yield part, p, fingerprint(p)
        except (OSError, ValueError, RuntimeError):
            print("[retention] keeping unsafe build path", part, file=sys.stderr)


def clean(ticket, lane, path, binding, data, previous):
    history = data["history"]
    _, root = location(lane)
    candidates = []
    if root is not None:
        require(re.fullmatch(VERSION, path.name), "unrecognized release name")
        new_id = identity(lane, path)
        require(history.get(path.name, new_id) == new_id, "registered release changed")
        history.pop(path.name, None)
        history[path.name] = new_id
        keep = protected_releases(lane, history, previous)
        if previous and previous != str(path):
            candidates = [name for name in history if name not in keep]
    plan = MODE != "apply" or not data["runs"]
    report = {"at": int(time.time()), "target": str(path), "plan": plan, "removed": [],
              "kept": [], "before": space(), "candidates": candidates.copy()}

    def stable():
        check_lock()
        require(live(lane) == path and anchor(lane, path) == binding, "release changed")
        if previous:
            physical(Path(previous))

    for name in candidates:
        old = root / name
        try:
            stable()
            if not os.path.lexists(old):
                history.pop(name)
                continue
            require(name not in protected_releases(lane, history, previous), "rollback target")
            require(not referenced(old) and identity(lane, old) == history[name], "changed or in use")
            stable()
            if not plan:
                for p in parts(lane, old):
                    shutil.rmtree(p)
                history.pop(name)
                report["removed"].append(name)
        except (OSError, RuntimeError, ValueError):
            report["kept"].append(name)

    if lane == "main":
        for part, p, key in workspace(ticket, data["cache"]):
            report["candidates"].append(part)
            try:
                stable()
                require(not referenced(p) and key == fingerprint(p), "cache in use or changed")
                stable()
                if plan:
                    data["cache"][part] = stamp(p) + [key]
                else:
                    shutil.rmtree(p)
                    data["cache"].pop(part, None)
                    report["removed"].append(part)
            except (OSError, RuntimeError, ValueError):
                report["kept"].append(part)
    stable()
    report["after"] = space()
    data["runs"] = (data["runs"] + [report])[-30:]
    if MODE == "apply":
        store(lane, data)
    print("[retention]", json.dumps(report))
    return bool(report["removed"])


def next_dir(path):
    if APP in ("learning", "hongrun-auth", "chronolife", "timehacker"):
        path = PROD / "standalone"
    if APP == "yijing-flow":
        path = path / "apps/web"
    for pattern in (".next/BUILD_ID", "*/.next/BUILD_ID", "*/*/.next/BUILD_ID"):
        found = list(path.glob(pattern))
        if len(found) == 1:
            return found[0].parent.resolve(strict=True)
    raise ValueError("no unique Next build")


def anchor(lane, path):
    root = path
    if APP == "fairytale":
        marker = "health.json" if lane == "main" else "manifest.json"
    elif KIND == "static":
        if APP == "explainit":
            root = path / "public"
        marker = APP + ".html" if APP in ("chronoglobe", "twelve-shichen", "zodiac-seal-almanac") else "index.html"
    else:
        root = next_dir(path)
        marker = "BUILD_ID"
    file = root / marker
    return [str(path), stamp(path)[:2], stamp(file), digest(file.read_bytes())]


def verify(lane, path, binding):
    require(live(lane) == path and anchor(lane, path) == binding, "active version changed")
    if KIND == "next":
        folder = next_dir(path)
        build = (folder / "BUILD_ID").read_text().strip()
        require(re.fullmatch(r"[A-Za-z0-9._-]+", build) and build not in (".", ".."), "bad build id")
        asset = "static/" + build + "/_buildManifest.js"
        same_file(folder, asset, "/_next/" + asset)
    verify_public(lane, path)
    require(live(lane) == path and anchor(lane, path) == binding, "version changed during probe")


def finish(encoded, targets):
    check_lock()
    ticket = json.loads(base64.urlsafe_b64decode(encoded))
    require(ticket["owner"] == token() and len(targets) == len(ticket["prior"]), "wrong deployment")
    accepted = []
    for (lane, prior), target in zip(ticket["prior"].items(), targets):
        path = live(lane)
        require(path == Path(target).resolve(strict=True), "wrong active target")
        binding = anchor(lane, path)
        verify(lane, path, binding)
        accepted.append((lane, path, binding, prior))
    if os.environ.get("HR_RELEASE_ID"):
        subprocess.run([sys.executable, "-IB", str(SOURCE / "ops/recovery.py"), "accept"], check=True)
    print("[retention] public checks passed", APP)
    if MODE == "off":
        return
    for lane, path, binding, prior in accepted:
        try:
            data = load(lane)
            removed = clean(ticket, lane, path, binding, data, prior)
        except Exception as error:
            print("[retention] cleanup incomplete; preserving deployment:", type(error).__name__, file=sys.stderr)
            return 4
        if removed:
            try:
                verify(lane, path, binding)
            except Exception as exc:
                print("[retention] post-clean verification failed:", type(exc).__name__, file=sys.stderr)
                return 3


if __name__ == "__main__":
    try:
        action, *args = sys.argv[1:]
        if action == "begin":
            begin(args)
        elif action == "verify-only" and APP == "timehacker":
            check_lock()
            require(json.loads(base64.urlsafe_b64decode(args[0]))["owner"] == token(), "wrong deployment")
            folder = next_dir(PROD)
            bid = (folder / "BUILD_ID").read_text().strip()
            require(re.fullmatch(r"[A-Za-z0-9_-]+", bid), "bad build id")
            asset = "static/" + bid + "/_buildManifest.js"
            same_file(folder, asset, "/_next/" + asset)
            verify_public("main", PROD)
            if os.environ.get("HR_RELEASE_ID"):
                subprocess.run([sys.executable, "-IB", str(SOURCE / "ops/recovery.py"), "accept"], check=True)
        elif action == "finish":
            sys.exit(finish(args[0], args[1:]))
        else:
            raise ValueError("expected begin or finish")
    except Exception as exc:
        print("[retention] refused:", str(exc) if type(exc) == ValueError else type(exc).__name__, file=sys.stderr)
        sys.exit(2)
