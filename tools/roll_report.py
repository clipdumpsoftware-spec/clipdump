"""Dev tool: measure what separates a person talking to camera from background crowd noise.

Run it with:   .venv/bin/python tools/roll_report.py ~/roll-test
               .venv/bin/python tools/roll_report.py ~/roll-test --out ~/Desktop

The folder you give it holds one subfolder per label you choose, for example:

    roll-test/a-roll-interview/        (clips, or symlinks to clips)
    roll-test/a-roll-walk-and-talk/
    roll-test/b-roll-crowd/
    roll-test/b-roll-quiet/

Every video and audio file inside each subfolder (including deeper folders) goes through
speech.analyse(), exactly as a scan would. It prints one row per file and writes two CSVs:
  roll_report.csv          the same table
  roll_report_summary.csv  min / median / max of each measurement, per label

The "roll_now" and "confidence_now" columns are what Clipdump decides today, for comparison.
Nothing here changes how Clipdump classifies clips.

Safety: it only reads your clips. It never writes into the folder you point it at (it refuses
an --out inside it), never moves or renames anything, and switches off networking for itself.
Everything stays on this Mac.
"""

from __future__ import annotations

import argparse
import csv
import socket
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsort import metadata, speech  # noqa: E402

COLUMNS = ["file", "label", "duration_s", "speech_ratio", "speech_seconds", *speech.FEATURE_KEYS,
           "roll_now", "confidence_now"]
MEASURES = ["speech_ratio", "speech_seconds", *speech.FEATURE_KEYS]


def _no_network(*_a, **_k):
    raise RuntimeError("roll_report.py never uses the network")


def find_clips(root: Path) -> list[tuple[str, Path]]:
    """(label, file) for every video/audio file in each labelled subfolder, sorted."""
    out = []
    for sub in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for f in sorted(sub.rglob("*")):
            if f.name.startswith(".") or not f.is_file():  # skips ._AppleDouble files and .DS_Store
                continue
            if metadata.media_type_for(f) in ("video", "audio"):
                out.append((sub.name, f))
    return out


def measure(label: str, path: Path, root: Path) -> dict:
    info = metadata.probe(path)
    result = speech.analyse(str(path), info["duration"], info["has_audio"])
    roll, conf = speech.classify_roll(info["media_type"], result)
    row = {"file": str(path.relative_to(root)), "label": label,
           "duration_s": round(info["duration"], 1) if info["duration"] else None,
           "roll_now": roll, "confidence_now": conf}
    row.update({k: result.get(k) for k in MEASURES})
    return row


def summarise(rows: list[dict]) -> list[dict]:
    """Per label and measurement: how many files had a value, and min / median / max."""
    out = []
    for label in sorted({r["label"] for r in rows}):
        group = [r for r in rows if r["label"] == label]
        for m in MEASURES:
            vals = [r[m] for r in group if isinstance(r[m], (int, float))]
            out.append({"label": label, "measure": m, "files": len(group), "with_value": len(vals),
                        "min": min(vals) if vals else None,
                        "median": round(statistics.median(vals), 3) if vals else None,
                        "max": max(vals) if vals else None})
    return out


def _cell(v) -> str:
    return "-" if v is None else str(v)


def print_table(rows: list[dict], columns: list[str]) -> None:
    widths = {c: max(len(c), *(len(_cell(r.get(c))) for r in rows)) for c in columns}
    print("  ".join(c.ljust(widths[c]) for c in columns))
    for r in rows:
        print("  ".join(_cell(r.get(c)).ljust(widths[c]) for c in columns))


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=columns)
        w.writeheader()
        w.writerows({c: "" if r.get(c) is None else r.get(c) for c in columns} for r in rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Print speech measurements for labelled test clips (read-only).")
    ap.add_argument("folder", type=Path, help="folder holding one subfolder per label")
    ap.add_argument("--out", type=Path, default=Path.cwd(), help="folder for the CSVs (default: current folder)")
    args = ap.parse_args(argv)

    socket.socket = _no_network  # type: ignore[assignment,misc]
    socket.create_connection = _no_network  # type: ignore[assignment]

    root = args.folder.expanduser().resolve()
    out_dir = args.out.expanduser().resolve()
    if not root.is_dir():
        print(f"Not a folder: {root}")
        return 2
    if out_dir == root or root in out_dir.parents:
        print(f"Refusing to write inside the footage folder ({root}). Run it from elsewhere or pass --out.")
        return 2
    if not out_dir.is_dir():
        print(f"--out must be an existing folder: {out_dir}")
        return 2

    clips = find_clips(root)
    if not clips:
        print(f"No video or audio files found in the subfolders of {root}.")
        return 1
    rows = []
    for n, (label, f) in enumerate(clips, 1):
        print(f"[{n}/{len(clips)}] {label}/{f.name}", file=sys.stderr)
        try:
            rows.append(measure(label, f, root))
        except Exception as e:  # one unreadable file shouldn't stop the report
            print(f"   skipped: {e}", file=sys.stderr)

    print()
    print_table(rows, COLUMNS)
    summary = summarise(rows)
    print("\nPer label (min / median / max; 'with_value' counts files where the measure exists):\n")
    print_table(summary, ["label", "measure", "files", "with_value", "min", "median", "max"])

    table_csv, summary_csv = out_dir / "roll_report.csv", out_dir / "roll_report_summary.csv"
    write_csv(table_csv, rows, COLUMNS)
    write_csv(summary_csv, summary, ["label", "measure", "files", "with_value", "min", "median", "max"])
    print(f"\nWrote {table_csv}\n  and {summary_csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
