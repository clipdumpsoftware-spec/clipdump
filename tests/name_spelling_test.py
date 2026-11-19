"""Checks the product name is spelt "clipdump" everywhere, from one constant.

Run it with:   .venv/bin/python tests/name_spelling_test.py

The name is written all lowercase wherever people can see it, and it's typed in exactly two
places: APP_NAME in clipsort/__init__.py (Python, and the build scripts read it from there) and
APP_NAME in ui/app.js (the page). This test reads the project's files (nothing is run) and lists
every hit, saying why each allowed one is allowed:

  1. Any capitalised "Clipdump" in any file: always a failure.
  2. Any "clipdump" typed into code instead of using APP_NAME: a failure unless it's one of the
     ALLOWED identifiers below (folder and file-format names that must never change, and the
     brand artwork's file names).
  3. Documents (README, licence notes, CLAUDE.md) can't use a constant; their hits are listed
     for information, and only a capitalised "Clipdump" fails there.
Comments and Python docstrings are skipped in step 2: nobody using the app sees them.
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Lowercase spellings that are identifiers, not the product name shown to people.
ALLOWED = [
    (r'const APP_NAME = "clipdump"', "the one JavaScript constant"),
    (r'^APP_NAME = "clipdump"', "the one Python constant"),
    (r'INTERIM_NAMES = \("Clipdump",\)', "the folder's one-day spelling (19 Nov 2026), matched exactly so it can be renamed"),
    (r'"\.clipdump"', "RUNS_DIR: the undo-log folder name, a file format that must not follow renames"),
    (r'"clipdump_preset"', "the key inside exported preset files, a file format"),
    (r'clipdump-icon-1024\.png|clipdump-mark\.svg|clipdump-icon\.svg|clipdump-wordmark', "the brand artwork's file names"),
    (r'com\.clipdump\.app', "the bundle identifier (reverse-DNS, lowercase by convention)"),
    (r'Run clipdump\.command', "the launcher's file name"),
]
CODE = {".py", ".js", ".html", ".css", ".sh", ".command", ".spec", ".plist"}
DOCS = {".md", ".txt", ".json"}
SKIP_DIRS = ("vendor/", "tests/", ".impeccable/", "assets/", "build_hooks/")  # tests and tooling aren't user-visible

results: list[tuple[str, str, str]] = []  # (verdict, where, text)


def files() -> list[Path]:
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard"],
                            capture_output=True, text=True, check=True).stdout.splitlines()
    out = [ROOT / f for f in listed if not f.startswith(SKIP_DIRS) and Path(f).suffix in CODE | DOCS
           or f in ("THIRD-PARTY-LICENSES", "Run clipdump.command")]
    if (ROOT / "CLAUDE.md").is_file() and ROOT / "CLAUDE.md" not in out:  # kept out of git on purpose
        out.append(ROOT / "CLAUDE.md")
    return [f for f in out if f.is_file()]


def allowed(text: str) -> str | None:
    for pattern, why in ALLOWED:
        if re.search(pattern, text):
            rest = re.sub(pattern, "", text)
            if "clipdump" not in rest.lower():
                return why
    return None


def python_strings(path: Path):
    """(line, text) for every string in the file except docstrings."""
    tree = ast.parse(path.read_text())
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docstrings.add(id(first.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield node.lineno, node.value


def strip_comments(path: Path) -> list[str]:
    """The file's lines with comments blanked out (keeping line numbers)."""
    text = path.read_text()
    blank = lambda m: re.sub(r"[^\n]", " ", m.group(0))
    if path.suffix in (".js", ".css"):
        text = re.sub(r"/\*.*?\*/", blank, text, flags=re.S)
        if path.suffix == ".js":
            text = re.sub(r"(?m)^\s*//.*$|(?<=[;{}),])\s*//.*$", blank, text)
    elif path.suffix in (".html", ".plist"):
        text = re.sub(r"<!--.*?-->", blank, text, flags=re.S)
    else:  # shell scripts
        text = re.sub(r"(?m)(^|\s)#.*$", blank, text)
    return text.splitlines()


def scan():
    for path in files():
        rel = str(path.relative_to(ROOT))
        raw = path.read_text(errors="ignore").splitlines()
        for n, line in enumerate(raw, 1):  # 1. capitalised, anywhere
            if "Clipdump" in line:
                # The only allowed capital: the old one-day folder name, quoted, where it's handled
                if rel in ("clipsort/paths.py", "CLAUDE.md") and "Clipdump" not in line.replace('"Clipdump"', ""):
                    results.append(("ok", f"{rel}:{n}", "allowed, the folder's one-day spelling, quoted: " + line.strip()[:110]))
                else:
                    results.append(("FAIL", f"{rel}:{n}", "capitalised: " + line.strip()[:110]))
        if path.suffix in DOCS or rel == "THIRD-PARTY-LICENSES" or rel == "CLAUDE.md":
            for n, line in enumerate(raw, 1):  # 3. documents: listed only
                if "clipdump" in line:
                    results.append(("DOC", f"{rel}:{n}", line.strip()[:110]))
            continue
        if path.suffix == ".py" or rel.endswith(".spec"):  # 2. code
            hits = [(n, s) for n, s in python_strings(path) if "clipdump" in s.lower()]
        else:
            hits = [(n, l) for n, l in enumerate(strip_comments(path), 1) if "clipdump" in l.lower()]
        for n, text in hits:
            line = raw[n - 1].strip()
            why = allowed(line)
            results.append(("ok" if why else "FAIL", f"{rel}:{n}", (f"allowed, {why}: " if why else "typed instead of APP_NAME: ") + line[:110]))


scan()
for verdict in ("FAIL", "ok", "DOC"):
    rows = [r for r in results if r[0] == verdict]
    title = {"FAIL": "Failures", "ok": "Allowed in code", "DOC": "In documents (can't use the constant)"}[verdict]
    print(f"\n{title}: {len(rows)}")
    for _, where, text in rows:
        print(f"  {where}  {text}")
fails = sum(1 for r in results if r[0] == "FAIL")
print(f"\n{'OK' if not fails else 'FAILED'}: {fails} failure(s)")
sys.exit(1 if fails else 0)
