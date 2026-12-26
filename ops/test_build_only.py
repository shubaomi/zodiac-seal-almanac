"""Linux rehearsal with copies, loopback HTTP and no calls to the service manager."""
from contextlib import ExitStack
from pathlib import Path
import json
import os
import shutil
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_only as release
from build_only import site, require


def duplicate(path, dest):
    src = path.resolve()
    out = dest.parent / (dest.name + "-contents") if path.is_symlink() else dest
    if src.is_dir():
        shutil.copytree(src, out, symlinks=True,
                        ignore=lambda p, names: [n for n in names if
                            str((Path(p) / n).relative_to(src)) in site.CACHE])
    else:
        shutil.copy2(src, out)
    if path.is_symlink():
        dest.symlink_to(out, target_is_directory=True)
    if (src.parent / "node_modules").is_dir() and (src / "node_modules").is_dir():
        (dest.parent / "node_modules").symlink_to((src.parent / "node_modules").resolve())


def expect_failure(operation, reason):
    try:
        operation()
    except RuntimeError as exc:
        require(reason in str(exc), "unexpected guard")
    else:
        raise RuntimeError("guard missing: " + reason)


def drill(sha):
    d = release.STATE / ("ui-" + sha)
    meta = json.loads((d / "receipt.json").read_text())
    require(meta["sha"] == sha and meta["state"] in ("prepared", "verified"), "preview version required")
    release.verify(d, meta, "old")
    release.budget()
    with tempfile.TemporaryDirectory(dir=release.STATE) as folder, ExitStack() as stack:
        tmp = Path(folder)
        live, staged = tmp / "active", tmp / "state"
        staged.mkdir()
        duplicate(site.LIVE, live)
        duplicate(d / "standby", staged / "standby")
        running = ExitStack()
        stack.callback(running.close)
        preview = site.PREVIEW

        def activate(version):
            running.close()
            running.enter_context(site.preview(live, version))
            require(release.identity(live)["version"] == version, "wrong rehearsal version")

        pending = tmp / "pending"
        with patch.multiple(release, LIVE=live, STATE=tmp, PENDING=pending, activate=activate), \
                patch.object(site, "PORT", preview), patch.object(release, "guard", return_value=meta["guard"]) as guard, \
                patch.object(release, "accept") as confirm:
            def run(action):
                release.run(action, staged, sha, None, None)
            record = dict(meta, state="prepared", old=release.identity(live), new=release.identity(staged / "standby"))
            release.write(staged / "receipt.json", record)
            # Preview runs without production-only health probes.
            activate(record["old"]["version"])
            expect_failure(lambda: run("publish"), "wrong phase")
            release.write(staged / "receipt.json", dict(record, state="verified"))
            guard.return_value = {}
            expect_failure(lambda: run("publish"), "configuration")
            guard.return_value = meta["guard"]
            with patch.object(release, "budget", side_effect=RuntimeError("disk reserve")):
                expect_failure(lambda: run("publish"), "disk reserve")
            confirm.side_effect = RuntimeError("rejected")
            expect_failure(lambda: run("publish"), "rejected")
            run("check")
            confirm.side_effect = None
            run("publish")
            run("check")
            run("rollback")
            run("check")
            release.write(pending, {"sha": sha, "source": "old"})
            release.swap(live, staged / "standby")
            expect_failure(lambda: run("publish"), "interrupted")
            run("recover")
            run("check")
            require(not pending.exists() and release.identity(live) == record["old"], "rollback failure")
            running.close()
    release.verify(d, meta, "old")
    print("PASS: phase, config drift, disk, rejection, promotion, rollback, interrupted exchange and recovery")


if __name__ == "__main__":
    import fcntl
    import re
    require(re.fullmatch(r"[0-9a-f]{40}", sys.argv[1]), "full commit required")
    with (release.STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not release.PENDING.exists() and not (release.STATE / "pending").exists(), "pending recovery")
        drill(sys.argv[1])
