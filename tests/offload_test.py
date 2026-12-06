"""Checks card offload (clipsort/offload.py) with a fake card and fake drives.

Run it with:   .venv/bin/python tests/offload_test.py

Nothing real is touched. The "card" and the "drives" are disk images made with hdiutil in a
temporary folder and mounted under /Volumes (hidden from Finder), so pulling a card or unplugging
a drive mid-copy can be done for real with "hdiutil detach -force". The files on the card are
random bytes with camera-like names: no real footage. clipdump's home folder is a throwaway one.
Everything is detached and deleted at the end. It needs about 4 GB of free space for a while.

It checks: two drives; primary only; backup later + sync without the card; an existing folder
with the same name; source = destination and other preflight problems; odd and empty files;
a 3 GB file with small memory use; a drive that fills up; a drive unplugged mid-copy; the card
pulled mid-copy; one flipped byte (verify must fail); resume after an interruption, which skips
verified files by checksum; Cancel at each stage; the Mac kept awake only while running;
progress and time left; the Undo safeguard; and Eject.
"""

import hashlib
import os
import plistlib
import random
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="clipsort-offload-test-"))
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import offload  # noqa: E402
from clipsort.offload import Offloader  # noqa: E402

offload.CHUNK = 256 * 1024  # small pieces, so a 25 MB card has plenty of moments to interrupt

PASSED, FAILED = [], []
MOUNTED: dict[str, Path] = {}  # volume name -> image file


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(("PASS  " if ok else "FAIL  ") + name + (f"   ({detail})" if detail and not ok else ""))


# ---------------------------------------------------------------------- disk images

def make_image(volname: str, size: str, fs: str) -> Path:
    """Create a disk image and mount it at /Volumes/<volname>. APFS/HFS+ images are sparse, so
    they only take the space actually used."""
    sparse = fs != "ExFAT"
    image = TMP / f"{volname}.{'sparseimage' if sparse else 'dmg'}"
    cmd = ["hdiutil", "create", "-quiet", "-size", size, "-fs", fs, "-volname", volname, "-o", str(image)]
    if sparse:
        cmd[2:2] = ["-type", "SPARSE"]
    subprocess.run(cmd, check=True)
    MOUNTED[volname] = image
    return attach(volname)


def attach(volname: str) -> Path:
    out = subprocess.run(["hdiutil", "attach", "-nobrowse", "-plist", str(MOUNTED[volname])],
                         check=True, capture_output=True).stdout
    mounts = [e["mount-point"] for e in plistlib.loads(out)["system-entities"] if "mount-point" in e]
    assert mounts == [f"/Volumes/{volname}"], f"mounted at {mounts}, expected /Volumes/{volname}"
    return Path(mounts[0])


def detach(volname: str) -> None:
    subprocess.run(["hdiutil", "detach", "-force", "-quiet", f"/Volumes/{volname}"], check=False)
    for _ in range(50):
        if not Path(f"/Volumes/{volname}").exists():
            return
        time.sleep(0.1)


# ---------------------------------------------------------------------- the fake card

ODD_NAMES = ["Café ☕ #1 (copy) & more.MOV", "  spaced name .MOV", "-starts-with-dash.MOV",
             "L" * 200 + ".MOV", "Ünïcödé_ﬁle_日本.MP4"]


def make_card(card: Path) -> None:
    rng = random.Random(7)

    def put(rel: str, size: int, when: int):
        p = card / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(rng.randbytes(size))
        os.utime(p, (when, when))

    base = 1_763_000_000  # mid-November 2025: capture times clipdump would read
    put("DCIM/100_PANA/P1000001.MOV", 3_000_000, base)
    put("DCIM/100_PANA/P1000002.MOV", 5_242_881, base + 60)   # not a whole number of pieces
    put("DCIM/100_PANA/P1000003.MOV", 2_000_000, base + 120)
    put("PRIVATE/PANA_GRP/P1000003.XML", 4_000, base + 120)
    put("DCIM/DJI_001/DJI_20251113_0001_D.MP4", 4_000_000, base + 600)
    put("DCIM/DJI_001/DJI_20251113_0001_D.SRT", 12_000, base + 600)
    put("DCIM/DJI_001/DJI_20251113_0001_D.LRF", 1_000_000, base + 600)
    put("DCIM/DJI_001/DJI_20251113_0001_D.THM", 0, base + 600)  # zero bytes
    for i, name in enumerate(ODD_NAMES):
        put(f"DCIM/100_PANA/{name}", 700_000 + i, base + 900 + i)
    put("MISC/EMPTY.TXT", 0, base + 1000)
    (card / "DCIM/EMPTYDIR").mkdir(parents=True)
    # macOS junk that must NOT be copied
    put(".DS_Store", 6_148, base)
    put("DCIM/.DS_Store", 6_148, base)
    put("DCIM/100_PANA/._P1000001.MOV", 4_096, base)
    for rel, size in ((".Spotlight-V100/Store-V2/store.db", 50_000), (".fseventsd/0000000000a", 3_000),
                      (".Trashes/501/old.MOV", 20_000)):
        try:
            put(rel, size, base)
        except PermissionError:
            pass  # macOS guards some of these names itself; the ones it allows are enough


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def card_diff(card: Path, before: dict) -> str:
    """Which card files differ from the snapshot, for a failing check's message."""
    now = snapshot(card)
    return ", ".join(sorted(k for k in before.keys() | now.keys() if before.get(k) != now.get(k)))


def snapshot(card: Path) -> dict:
    """Every file on the card (junk included): size, modified time and checksum. Skips the
    folders macOS itself writes to when a drive is plugged in (.Trashes/._501 appears on
    re-mount, for example), since those change without clipdump doing anything."""
    out = {}
    for folder, _dirs, names in os.walk(card):
        if Path(folder).relative_to(card).parts[:1] in ((".Trashes",), (".fseventsd",), (".Spotlight-V100",)):
            continue
        for n in names:
            p = Path(folder, n)
            st = p.stat()
            out[p.relative_to(card).as_posix()] = (st.st_size, st.st_mtime_ns, sha(p))
    return out


def expected(card_snap: dict) -> dict:
    """The files an offload should copy: everything but the junk."""
    def junk(rel):
        parts = rel.split("/")
        return any(offload.is_junk(d, folder=True) for d in parts[:-1]) or offload.is_junk(parts[-1])
    return {k: v for k, v in card_snap.items() if not junk(k)}


def copy_matches(folder: Path, want: dict) -> tuple[bool, str]:
    """Is the folder exactly the card's files (same content and modified time), and nothing else?"""
    got = {}
    for f, _d, names in os.walk(folder):
        for n in names:
            p = Path(f, n)
            got[p.relative_to(folder).as_posix()] = p
    if set(got) != set(want):
        return False, f"extra {sorted(set(got) - set(want))[:3]} missing {sorted(set(want) - set(got))[:3]}"
    for rel, (size, mtime, digest) in want.items():
        st = got[rel].stat()
        if st.st_size != size or abs(st.st_mtime_ns - mtime) > 2e9 or sha(got[rel]) != digest:
            return False, f"{rel} differs"
    return True, ""


def partials(*folders) -> list:
    return [str(p) for f in folders if f and Path(f).exists() for p in Path(f).rglob("*.partial")]


def caffeinate_running() -> bool:
    out = subprocess.run(["pgrep", "-f", f"caffeinate -i -m -w {os.getpid()}"], capture_output=True, text=True).stdout
    return bool(out.strip())


class Hooked(Offloader):
    """An Offloader that calls on(phase, offloader) before every piece of work, so a test can
    slow it down, cancel, or pull a drive at a chosen moment."""

    def __init__(self, on=None):
        super().__init__()
        self.on = on
        self.seen = {}

    def _checkpoint(self, phase):
        self.seen[phase] = self.seen.get(phase, 0) + 1
        if self.on:
            self.on(phase, self)
        super()._checkpoint(phase)


def run(o: Offloader, started: dict) -> dict:
    if not started.get("ok"):
        print("      could not start:", started)
        return {"state": "not started", "result": {}, "message": started.get("message", "")}
    return o.wait(300)


def fresh_dir(drive: Path, name: str) -> Path:
    d = drive / name
    d.mkdir()
    return d


# ---------------------------------------------------------------------- the tests

def main() -> None:
    card = make_image("CSCARD", "128m", "ExFAT")
    make_card(card)
    P = make_image("CSPRI", "4g", "APFS")
    B = make_image("CSBAK", "4g", "APFS")
    card_before = snapshot(card)
    want = expected(card_before)
    print(f"Fake card: {len(want)} files to copy, {sum(v[0] for v in want.values()) / 1e6:.1f} MB, "
          f"{len(card_before) - len(want)} junk files to leave behind\n")

    # 1. Two drives -------------------------------------------------------------------------
    print("Two drives")
    o = Offloader()
    pre = o.preflight(str(card), str(fresh_dir(P, "two")), str(fresh_dir(B, "two")))
    check("preflight passes and counts the files (junk left out)", pre["ok"] and pre["files"] == len(want), str(pre))
    check("default name is today's date + the card's name", pre["name"] == f"{time.strftime('%Y-%m-%d')} CSCARD", pre["name"])
    dated = fresh_dir(P, "dated-source") / "2026-11-30 Vienna Light Show"
    dated.mkdir()
    check("a source name that already starts with a date isn't given a second one",
          offload.default_name(dated) == "2026-11-30 Vienna Light Show", offload.default_name(dated))
    p = run(o, o.start(str(card), str(P / "two"), str(B / "two")))
    res = p["result"]
    check("finishes as done", p["state"] == "done", p.get("message"))
    pf, bf = Path(res["drives"]["primary"]["folder"]), Path(res["drives"]["backup"]["folder"])
    ok, why = copy_matches(pf, want)
    check("primary copy matches the card exactly (content, modified times, folders, no junk)", ok, why)
    ok, why = copy_matches(bf, want)
    check("backup copy matches the card exactly", ok, why)
    check("odd file names and zero-byte files copied", all((pf / "DCIM/100_PANA" / n).is_file() for n in ODD_NAMES)
          and (pf / "DCIM/DJI_001/DJI_20251113_0001_D.THM").stat().st_size == 0)
    m = offload.load_manifest(res["manifest"])
    check("manifest: every file verified on both drives, with a checksum",
          all(f["drives"] == {"primary": "verified", "backup": "verified"} and len(f["sha256"]) == 64 for f in m["files"]))
    check("manifest is in <primary>/.clipdump and a copy is on the backup",
          Path(res["manifest"]).parent == P / "two" / ".clipdump" and (B / "two" / ".clipdump" / Path(res["manifest"]).name).is_file())
    sm = offload.summary(m, res["manifest"])
    check("summary: both folders found, so Scan and Sync stay available",
          sm["drives"]["primary"]["found"] is True and sm["drives"]["backup"]["found"] is True and sm["can_scan"], str(sm["drives"]))
    gone = pf.with_name(pf.name + " moved")
    pf.rename(gone)  # what happens when someone deletes or moves the folder in the Finder
    sm = offload.summary(m, res["manifest"])
    check("summary: a primary folder that was moved is reported as not found, with no Scan or Sync",
          sm["drives"]["primary"]["found"] is False and not sm["can_scan"] and not sm["can_sync"]
          and sm["drives"]["backup"]["found"] is True, str(sm["drives"]))
    gone.rename(pf)
    check("summary: found again once it's back", offload.summary(m, res["manifest"])["drives"]["primary"]["found"] is True)
    check("progress counts every file copied and verified on each drive",
          all(p["drives"][r]["verified_files"] == len(want) and p["drives"][r]["copied_bytes"] == p["bytes_total"] for r in ("primary", "backup")),
          str(p["drives"]))
    check("no .partial files left", not partials(pf, bf))
    check("the card is unchanged", snapshot(card) == card_before, card_diff(card, card_before))
    check("Mac allowed to sleep again after the run", o.awake is not None and o.awake.poll() is not None and not caffeinate_running())
    two_manifest = res["manifest"]

    # 2. Primary only ----------------------------------------------------------------------------
    print("\nPrimary only")
    o = Offloader()
    p = run(o, o.start(str(card), str(fresh_dir(P, "solo"))))
    res = p["result"]
    ok, why = copy_matches(Path(res["drives"]["primary"]["folder"]), want)
    check("primary-only offload done and matches", p["state"] == "done" and ok, why or p.get("message"))
    check("no backup in the record", "backup" not in offload.load_manifest(res["manifest"])["destinations"])
    solo_manifest = res["manifest"]

    # 3. An existing folder with the same name --------------------------------------------------
    print("\nExisting files in the destination")
    root = fresh_dir(P, "existing")
    name = f"{time.strftime('%Y-%m-%d')} CSCARD"
    (root / name).mkdir()
    (root / name / "DCIM").mkdir()
    (root / name / "DCIM" / "keep.txt").write_text("mine")
    (root / f"{name} 2").mkdir()
    o = Offloader()
    p = run(o, o.start(str(card), str(root)))
    folder = Path(p["result"]["drives"]["primary"]["folder"])
    check("a new folder gets the next free number (… 3)", folder.name == f"{name} 3", folder.name)
    check("the existing folders and file are untouched", (root / name / "DCIM" / "keep.txt").read_text() == "mine"
          and os.listdir(root / f"{name} 2") == [])
    o = Offloader()
    p = run(o, o.start(str(card), str(root), name="My shoot: day/1 "))
    check("a typed name is made safe for a folder", Path(p["result"]["drives"]["primary"]["folder"]).name == "My shoot- day-1",
          p["result"]["drives"]["primary"]["folder"])

    # 4. Preflight problems ---------------------------------------------------------------------
    print("\nPreflight")
    o = Offloader()
    probs = lambda *a, **k: " ".join(o.preflight(*a, **k)["problems"])
    check("source = destination refused", "the card itself" in probs(str(card), str(card)))
    check("destination inside the card refused", "the card itself" in probs(str(card), str(card / "DCIM")))
    check("backup on the same drive as the primary refused", "same drive" in probs(str(card), str(P / "two"), str(P / "solo")))
    check("unplugged primary explained", "isn't connected" in probs(str(card), "/Volumes/CS_NOT_HERE/x"))
    check("unplugged card explained", "isn't connected" in probs("/Volumes/CS_NO_CARD", str(P)))
    locked = TMP / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    check("read-only destination explained", "can't write" in probs(str(card), str(locked)).lower())
    secret = TMP / "secret"
    secret.mkdir()
    secret.chmod(0o000)
    check("unreadable source gives the Removable Volumes advice", "Removable Volumes" in probs(str(secret), str(P)))
    secret.chmod(0o755)
    real_free = offload._free_space
    offload._free_space = lambda path: 1_000_000
    check("not enough space explained with sizes", "needs 1.0 GB free" in probs(str(card), str(P / "two")), probs(str(card), str(P / "two")))
    offload._free_space = real_free
    check("an empty card is refused", "nothing on the card" in probs(str(TMP / "home"), str(P)))
    check("a failed preflight never keeps the Mac awake", Offloader().awake is None and not caffeinate_running())

    # 5. Backup later, then sync without the card -----------------------------------------------
    print("\nBackup later + sync")
    o = Offloader()
    p = run(o, o.start(str(card), str(fresh_dir(P, "later")), backup_later=True))
    res = p["result"]
    check("done with the backup recorded as pending", p["state"] == "done" and res["backup_pending"], str(res.get("drives")))
    detach("CSCARD")
    p = run(o, o.sync_backup(res["manifest"], str(fresh_dir(B, "later"))))
    m = offload.load_manifest(res["manifest"])
    ok, why = copy_matches(Path(m["destinations"]["backup"]["folder"]), want)
    check("sync copies from the primary with the card out, and verifies", p["state"] == "done" and ok, why or p.get("message"))
    check("every file now verified on both drives", all(set(f["drives"].values()) == {"verified"} for f in m["files"]))
    attach("CSCARD")

    # 6. One flipped byte ------------------------------------------------------------------------
    print("\nA flipped byte")
    victim = "DCIM/100_PANA/P1000002.MOV"

    def flip(phase, off):
        if phase == "before verify" and off.seen[phase] == 1:
            f = Path(off._ctx["m"]["destinations"]["primary"]["folder"]) / victim
            with open(f, "r+b") as fh:
                fh.seek(1_000_000)
                b = fh.read(1)
                fh.seek(1_000_000)
                fh.write(bytes([b[0] ^ 1]))
    o = Hooked(flip)
    p = run(o, o.start(str(card), str(fresh_dir(P, "flip")), str(fresh_dir(B, "flip"))))
    res = p["result"]
    m = offload.load_manifest(res["manifest"])
    fv = next(f for f in m["files"] if f["path"] == victim)
    pf = Path(res["drives"]["primary"]["folder"])
    check("verify catches it: run not done, file failed on the primary", p["state"] == "stopped" and fv["drives"]["primary"] == "failed", p.get("message"))
    check("the bad copy isn't left under its real name", not (pf / victim).exists())
    check("the same file is verified on the backup", fv["drives"]["backup"] == "verified")
    check("every other file verified on both", all(set(f["drives"].values()) == {"verified"} for f in m["files"] if f["path"] != victim))
    o = Hooked()
    p = run(o, o.resume(res["manifest"]))
    ok, why = copy_matches(pf, want)
    check("resume copies it again and finishes", p["state"] == "done" and ok, why or p.get("message"))
    check("resume only re-copied that one file", p["drives"]["primary"]["copied_files"] == 1 and "backup" in p["drives"]
          and p["drives"]["backup"]["copied_files"] == 0, str(p["drives"]))

    # 7. Resume after an interruption, and skipping by checksum ----------------------------------
    print("\nResume")
    o = Hooked(lambda ph, off: off.cancel() if ph == "copy" and off.seen["copy"] == 40 else None)
    p = run(o, o.start(str(card), str(fresh_dir(P, "resume")), str(fresh_dir(B, "resume"))))
    res = p["result"]
    m = offload.load_manifest(res["manifest"])
    copied_before = sum(f["drives"]["primary"] == "copied" for f in m["files"])
    check("interrupted part-way", p["state"] == "cancelled" and 0 < copied_before < len(want), f"{p['state']} {copied_before}")
    check("nothing half-written under a final name, no .partial",
          not partials(res["drives"]["primary"]["folder"], res["drives"]["backup"]["folder"]) and all(
              (Path(res["drives"][r]["folder"]) / f["path"]).exists() == (f["drives"][r] == "copied")
              for f in m["files"] for r in ("primary", "backup")))
    o = Hooked()
    p = run(o, o.resume(res["manifest"]))
    check("resume finishes", p["state"] == "done", p.get("message"))
    check("resume didn't copy the already-copied files again",
          p["drives"]["primary"]["copied_files"] == len(want) - copied_before, str(p["drives"]["primary"]))
    ok, why = copy_matches(Path(res["drives"]["primary"]["folder"]), want)
    check("result matches the card", ok, why)
    # Now change one verified copy (same name, size and time) and delete another, then resume
    pf = Path(res["drives"]["primary"]["folder"])
    tampered, deleted = pf / "DCIM/100_PANA/P1000001.MOV", pf / "DCIM/100_PANA/P1000003.MOV"
    st = tampered.stat()
    data = bytearray(tampered.read_bytes())
    data[10] ^= 0xFF
    tampered.write_bytes(bytes(data))
    os.utime(tampered, ns=(st.st_atime_ns, st.st_mtime_ns))
    deleted.unlink()
    o = Hooked()
    p = run(o, o.resume(res["manifest"]))
    m = offload.load_manifest(res["manifest"])
    status = {f["path"]: f["drives"]["primary"] for f in m["files"]}
    check("a verified copy with the same name and size but different content is caught",
          status["DCIM/100_PANA/P1000001.MOV"] == "changed" and p["state"] == "stopped", p.get("message"))
    check("…and left alone (not overwritten)", tampered.read_bytes() == bytes(data))
    check("a missing copy is copied again; the rest are skipped",
          deleted.is_file() and status["DCIM/100_PANA/P1000003.MOV"] == "verified" and p["drives"]["primary"]["copied_files"] == 1,
          str(p["drives"]["primary"]))

    # 8. A drive that fills up -------------------------------------------------------------------
    print("\nA drive that fills up")
    small = make_image("CSFULL", "16m", "HFS+")
    offload._free_space = lambda path: 10**12  # get past preflight, to test running out mid-copy
    o = Offloader()
    p = run(o, o.start(str(card), str(small)))
    offload._free_space = real_free
    res = p["result"]
    m = offload.load_manifest(res["manifest"])
    folder = Path(res["drives"]["primary"]["folder"])
    on_drive = {q.relative_to(folder).as_posix() for q in folder.rglob("*") if q.is_file()}
    check("stops with a plain message", p["state"] == "stopped" and "is full" in p["message"], p["message"])
    check("no .partial left, and every file under its real name is a complete, recorded copy",
          not partials(folder) and all(next(f for f in m["files"] if f["path"] == r)["drives"]["primary"] in ("copied", "verified")
                                       for r in on_drive) and all((folder / r).stat().st_size == want[r][0] for r in on_drive))
    check("the file being copied is marked failed in the record",
          any(f["drives"]["primary"] == "failed" and f["errors"].get("primary") for f in m["files"]))
    check("Mac allowed to sleep again after a failure", o.awake.poll() is not None and not caffeinate_running())
    e = o.eject(res["manifest"])
    check("eject refused while files aren't verified anywhere", not e["ok"] and "aren't verified" in e["message"], e["message"])
    detach("CSFULL")

    # 9. Backup drive unplugged mid-copy ---------------------------------------------------------
    print("\nBackup unplugged mid-copy")
    pulled = {}

    def pull_backup(phase, off):
        if phase == "copy" and off.seen["copy"] == 30 and not pulled:
            pulled["at"] = off.progress["bytes_done"]
            detach("CSBAK")
    o = Hooked(pull_backup)
    p = run(o, o.start(str(card), str(fresh_dir(P, "unplug")), str(fresh_dir(B, "unplug"))))
    res = p["result"]
    check("stops and says the drive was disconnected", p["state"] == "stopped" and "disconnected" in p["message"], p["message"])
    check("the backup is marked stopped in the record", offload.load_manifest(res["manifest"])["destinations"]["backup"]["status"] == "stopped")
    check("no .partial left on the primary", not partials(res["drives"]["primary"]["folder"]))
    o = Offloader()
    blocked = o.resume(res["manifest"])
    check("resume without the backup explains it's not connected", not blocked["ok"] and "isn't connected" in blocked["message"], blocked.get("message"))
    p = run(o, o.resume(res["manifest"], backup_later=True))
    check("resume on the primary alone finishes, backup left pending",
          p["state"] == "done" and p["result"]["backup_pending"], p.get("message"))
    attach("CSBAK")
    p = run(o, o.sync_backup(res["manifest"]))
    m = offload.load_manifest(res["manifest"])
    ok, why = copy_matches(Path(m["destinations"]["backup"]["folder"]), want)
    check("sync later finishes into the same backup folder, verified", p["state"] == "done" and ok
          and m["destinations"]["backup"]["folder"] == res["drives"]["backup"]["folder"], why or p.get("message"))

    # 10. The card pulled mid-copy ----------------------------------------------------------------
    print("\nCard pulled mid-copy")
    o = Hooked(lambda ph, off: detach("CSCARD") if ph == "copy" and off.seen["copy"] == 50 else None)
    p = run(o, o.start(str(card), str(fresh_dir(P, "pulled")), str(fresh_dir(B, "pulled"))))
    res = p["result"]
    check("stops and says the card was removed", p["state"] == "stopped" and "was removed" in p["message"], p["message"])
    check("no .partial on either drive", not partials(res["drives"]["primary"]["folder"], res["drives"]["backup"]["folder"]))
    check("Mac allowed to sleep again", o.awake.poll() is not None and not caffeinate_running())
    check("resume without the card explains", "isn't connected" in Offloader().resume(res["manifest"])["message"])
    attach("CSCARD")
    o = Offloader()
    p = run(o, o.resume(res["manifest"]))
    ok1, why1 = copy_matches(Path(res["drives"]["primary"]["folder"]), want)
    ok2, why2 = copy_matches(Path(res["drives"]["backup"]["folder"]), want)
    check("card back in: resume finishes on both drives", p["state"] == "done" and ok1 and ok2, why1 or why2 or p.get("message"))
    check("the card is still unchanged", snapshot(card) == card_before, card_diff(card, card_before))

    # 11. Cancel at each stage --------------------------------------------------------------------
    print("\nCancel at each stage")
    for stage, nth in (("copy", 1), ("copy", 60), ("before verify", 1), ("verify", 20)):
        o = Hooked(lambda ph, off, s=stage, n=nth: off.cancel() if ph == s and off.seen[ph] == n else None)
        p = run(o, o.start(str(card), str(fresh_dir(P, f"cancel-{stage}-{nth}")), str(fresh_dir(B, f"cancel-{stage}-{nth}"))))
        res = p["result"]
        m = offload.load_manifest(res["manifest"])
        clean = not partials(res["drives"]["primary"]["folder"], res["drives"]["backup"]["folder"])
        check(f"cancel during {stage} (piece {nth}): stops cleanly, recorded, Mac can sleep",
              p["state"] == "cancelled" and m["state"] == "cancelled" and clean and o.awake.poll() is not None,
              f"{p['state']} {m['state']} clean={clean}")
        o = Offloader()
        p = run(o, o.resume(res["manifest"]))
        check("…then resume finishes", p["state"] == "done", p.get("message"))
    # cancel while checking earlier copies on resume, and while syncing a backup
    o = Hooked(lambda ph, off: off.cancel() if ph == "recheck" and off.seen[ph] == 5 else None)
    p = run(o, o.resume(two_manifest))
    check("cancel while re-checking earlier copies", p["state"] == "cancelled", p["state"])
    o = Hooked()
    check("…then resume finishes", run(o, o.resume(two_manifest))["state"] == "done")
    o = Offloader()
    later = run(o, o.start(str(card), str(fresh_dir(P, "cancel-sync")), backup_later=True))["result"]["manifest"]
    o = Hooked(lambda ph, off: off.cancel() if ph == "copy" and off.seen[ph] == 30 else None)
    p = run(o, o.sync_backup(later, str(fresh_dir(B, "cancel-sync"))))
    m = offload.load_manifest(later)
    check("cancel while syncing the backup", p["state"] == "cancelled" and not partials(m["destinations"]["backup"]["folder"]), p["state"])
    o = Offloader()
    check("…then sync again finishes", run(o, o.sync_backup(later))["state"] == "done")

    # 12. Keeping the Mac awake, progress and time left -------------------------------------------
    print("\nProgress, time left and staying awake")
    samples, awake_seen = [], []

    def slow(phase, off):
        if phase in ("copy", "verify"):
            time.sleep(0.05)
        if phase == "copy" and off.seen["copy"] == 5:
            awake_seen.append(caffeinate_running())
    o = Hooked(slow)
    started = o.start(str(card), str(fresh_dir(P, "progress")), str(fresh_dir(B, "progress")))
    while o.busy():
        samples.append(o.snapshot())
        time.sleep(0.5)
    p = o.snapshot()
    for s in samples[::4]:
        eta = "working it out" if s["eta"] is None else f"{s['eta']:.0f}s"
        print(f"      {s['elapsed'] or 0:5.1f}s  {s['phase']:<10} {s['bytes_done'] / 1e6:5.1f} MB read  "
              f"P {s['drives'].get('primary', {}).get('verified_bytes', 0) / 1e6:4.1f} MB verified  "
              f"{(s['speed'] or 0) / 1e6:5.1f} MB/s  time left {eta}  {s['current'][:30]}")
    etas = [s["eta"] for s in samples if s["eta"] is not None]
    check("caffeinate runs during the offload", awake_seen == [True])
    check("progress shows phase, current file, per-drive bytes and speed",
          any(s["phase"] == "Copying" and s["current"] and s["drives"]["backup"].get("copied_bytes") and s["speed"] for s in samples)
          and any(s["phase"] == "Verifying" for s in samples))
    check("a time-left estimate appears and counts down", len(etas) >= 3 and etas[-1] < etas[0], str(etas[:6]))
    check("finished with no time left showing", p["state"] == "done" and p["eta"] is None)

    # 13. A multi-GB file, with small memory use --------------------------------------------------
    print("\nA 3 GB file")
    big_src = make_image("CSBIGSRC", "4g", "APFS")
    big = big_src / "CLIP/BIG.MOV"
    big.parent.mkdir()
    with open(big, "wb") as fh:  # sparse: 3 GB long, but only a little real data
        fh.truncate(3 * 1024**3 + 12345)
        for at in (0, 1024**3, 3 * 1024**3):
            fh.seek(at)
            fh.write(os.urandom(4096))
    big_dst = make_image("CSBIGDST", "5g", "APFS")
    offload.CHUNK = 8 * 1024 * 1024  # the real size, for a realistic speed
    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    t0 = time.monotonic()
    o = Offloader()
    p = run(o, o.start(str(big_src / "CLIP"), str(big_dst)))  # a folder as the source, not a whole card
    secs = time.monotonic() - t0
    grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss_before) / 1e6
    out = Path(p["result"]["drives"]["primary"]["folder"]) / "BIG.MOV"
    check("3 GB file copied and verified", p["state"] == "done" and out.stat().st_size == big.stat().st_size, p.get("message"))
    print(f"      3.2 GB copied + verified in {secs:.1f}s; peak memory grew by {grew:.0f} MB")
    check("memory stays small (under 150 MB extra)", grew < 150, f"{grew:.0f} MB")
    check("a folder (not a card) can't be ejected", "not a card" in o.eject(p["result"]["manifest"])["message"])
    offload.CHUNK = 256 * 1024
    detach("CSBIGSRC")
    detach("CSBIGDST")

    # 14. Api pass-through ------------------------------------------------------------------------
    print("\nApi")
    from clipsort.server import Api
    api = Api()
    pre = api.offload_preflight(str(card), str(fresh_dir(P, "api")))
    st = api.start_offload(str(card), str(P / "api"))
    while api.offload_progress()["state"] == "running":
        time.sleep(0.2)
    check("Api methods preflight, start and report progress", pre["ok"] and st["ok"] and api.offload_progress()["state"] == "done")

    # 15. Undo safeguard --------------------------------------------------------------------------
    print("\nUndo")
    o = Offloader()
    ask = o.undo(two_manifest)
    check("undo without confirmation only returns the warning", not ask["ok"] and ask.get("needs_confirmation")
          and "only verified copy" in ask["message"], ask["message"])
    print("      “" + ask["message"] + "”")
    m = offload.load_manifest(two_manifest)
    pf, bf = Path(m["destinations"]["primary"]["folder"]), Path(m["destinations"]["backup"]["folder"])
    touched = pf / "DCIM/100_PANA/P1000003.MOV"
    os.utime(touched, (time.time(), time.time()))
    (pf / "DCIM/my notes.txt").write_text("added by me")
    detach("CSBAK")
    ask = o.undo(two_manifest)
    check("with the backup unplugged, the warning says the other drive isn't there",
          "isn't connected" in ask["message"] and "only verified copy" in ask["message"], ask["message"])
    done = o.undo(two_manifest, confirm=True)
    check("undo removes only unchanged files it copied", done["ok"] and done["removed"] == len(want) - 1, str(done))
    check("a copy modified since is kept, and so is a file you added",
          touched.is_file() and (pf / "DCIM/my notes.txt").read_text() == "added by me")
    check("the unplugged backup is reported and left for later", any("isn't connected" in x for x in done["problems"]))
    check("the card is untouched by undo", snapshot(card) == card_before, card_diff(card, card_before))
    attach("CSBAK")
    done = o.undo(two_manifest, confirm=True)
    m = offload.load_manifest(two_manifest)
    check("undo again with the backup back: its copy removed, its folder gone",
          done["removed"] == len(want) and not bf.exists() and m["undone"].get("backup") and not m["undone"].get("primary"), str(done))
    o.undo_lock.acquire()  # as if an Undo were still running (a double click in the window)
    again = o.undo(two_manifest, confirm=True)
    o.undo_lock.release()
    check("a second Undo while one is running is refused and changes nothing",
          not again["ok"] and "already running" in again["message"] and touched.is_file(), again["message"])
    shutil.rmtree(pf)  # the offload's folder deleted by hand (in Finder, say), drive still connected
    done = o.undo(two_manifest, confirm=True)
    m = offload.load_manifest(two_manifest)
    check("with the folder already gone, Undo finishes: nothing kept, record says undone",
          done["ok"] and not done["kept"] and not done["problems"] and m["state"] == "undone"
          and all(f["drives"]["primary"] == "removed" for f in m["files"]), str(done))

    # 16. Eject -------------------------------------------------------------------------------------
    print("\nEject")
    e = Offloader().eject(solo_manifest)
    check("eject works once everything is verified, with a one-copy warning",
          e["ok"] and "Only one drive" in e["warning"] and not Path("/Volumes/CSCARD").exists(), str(e))
    attach("CSCARD")
    check("the card is unchanged at the very end", snapshot(card) == card_before, card_diff(card, card_before))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        FAILED.append("crashed")
    finally:
        for vol in MOUNTED:
            detach(vol)
        (TMP / "locked").chmod(0o755) if (TMP / "locked").exists() else None
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    sys.exit(1 if FAILED else 0)
