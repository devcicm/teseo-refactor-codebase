#!/usr/bin/env python3
"""Discovery read-only para refactor-codebase v2.3. No modifica el repo."""
from __future__ import annotations
import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from path_policy import CONFINEMENT, read_confined, Denied

SKIP_DIRS = {".git", "node_modules", "vendor", "dist", "build", "target",
             "bin", "obj", ".venv", "venv", "__pycache__"}
LANG = {
    ".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript",
    ".cjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".jsx": "JavaScript", ".java": "Java", ".cs": "C#",
    ".go": "Go", ".rs": "Rust", ".php": "PHP", ".rb": "Ruby",
    ".cpp": "C++", ".cc": "C++", ".c": "C", ".h": "C/C++",
    ".html": "HTML", ".css": "CSS", ".sql": "SQL",
}
MANIFESTS = {"package.json", "pyproject.toml", "requirements.txt", "go.mod",
             "Cargo.toml", "composer.json", "pom.xml", "Gemfile", "Makefile"}
PATTERNS = {
    "FE-15": re.compile(r"\binnerHTML\s*="),
    "FE-13": re.compile(r"\bvar\s+[A-Za-z_$]"),
    "FE-21/BE-21": re.compile(r"catch\s*\([^)]*\)\s*\{\s*\}", re.S),
    "BE-11": re.compile(r"\breadFileSync\s*\("),
    "BE-20": re.compile(r"\bconsole\.log\s*\("),
    "RES-05": re.compile(r"addEventListener\s*\(|setInterval\s*\(|setTimeout\s*\("),
}
# Assertion constructs that are part of the program (not only of its tests),
# and what can switch them off at run time. An inventory, never a finding:
# comments and strings are counted too. See references/aserciones.md.
ASSERTIONS = {
    ".py": (re.compile(r"^\s*assert\b", re.M), "PYTHONOPTIMIZE / -O / -OO strip them"),
    ".c": (re.compile(r"\bassert\s*\("), "NDEBUG compiles them out"),
    ".h": (re.compile(r"\bassert\s*\("), "NDEBUG compiles them out"),
    ".cpp": (re.compile(r"\bassert\s*\("), "NDEBUG compiles them out"),
    ".cc": (re.compile(r"\bassert\s*\("), "NDEBUG compiles them out"),
    ".java": (re.compile(r"\bassert\b"), "off by default: -ea enables them"),
    ".rs": (re.compile(r"\b(?:debug_)?assert(?:_eq|_ne)?!"), "debug_assert! is removed in release builds"),
    ".cs": (re.compile(r"\bDebug\.Assert\s*\("), "Debug.Assert is removed in release builds"),
    ".php": (re.compile(r"\bassert\s*\("), "zend.assertions can disable them"),
    ".js": (re.compile(r"\bassert(?:\.\w+)?\s*\("), "library-dependent: some throw, some do nothing"),
    ".mjs": (re.compile(r"\bassert(?:\.\w+)?\s*\("), "library-dependent: some throw, some do nothing"),
    ".cjs": (re.compile(r"\bassert(?:\.\w+)?\s*\("), "library-dependent: some throw, some do nothing"),
    ".jsx": (re.compile(r"\bassert(?:\.\w+)?\s*\("), "library-dependent: some throw, some do nothing"),
    ".ts": (re.compile(r"\bassert(?:\.\w+)?\s*\("), "library-dependent: some throw, some do nothing"),
    ".tsx": (re.compile(r"\bassert(?:\.\w+)?\s*\("), "library-dependent: some throw, some do nothing"),
}

def walk(root: Path):
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (Path(base)/d).is_symlink()]
        for name in files:
            p = Path(base) / name
            if not p.is_symlink():
                yield p

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(json.dumps({"status": "BLOCKED", "reason": "ROOT_NOT_DIRECTORY", "root": str(root)},
                         ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
    langs = Counter(); manifests = []; candidates = defaultdict(list); large = []
    assertions = defaultdict(lambda: {"files": 0, "assertions": 0, "liveness": ""})
    files_seen = 0
    files_analyzed = 0
    for p in walk(root):
        files_seen += 1
        # as_posix(): read_confined validates POSIX components, so a Windows
        # backslash would otherwise deny every read and return zero candidates.
        rel = p.relative_to(root).as_posix()
        if p.name in MANIFESTS or p.suffix in {".sln", ".csproj"}: manifests.append(rel)
        if p.suffix.lower() in LANG: langs[LANG[p.suffix.lower()]] += 1
        try:
            if p.stat().st_size > 250_000: large.append(rel)
            if p.suffix.lower() not in LANG or p.stat().st_size > 1_000_000: continue
            text = read_confined(root, rel, max_bytes=1_000_000).decode("utf-8", errors="ignore")
        except (OSError, Denied):
            continue
        files_analyzed += 1
        for cid, rx in PATTERNS.items():
            if rx.search(text): candidates[cid].append(rel)
        rx, liveness = ASSERTIONS.get(p.suffix.lower(), (None, None))
        if rx:
            hits = len(rx.findall(text))
            if hits:
                lang = LANG[p.suffix.lower()]
                assertions[lang]["files"] += 1
                assertions[lang]["assertions"] += hits
                assertions[lang]["liveness"] = liveness
    result = {
        "status": "UNVERIFIED" if files_analyzed == 0 else "CANDIDATES",
        "root": str(root), "files_seen": files_seen, "files_analyzed": files_analyzed, "languages": dict(langs),
        "manifests": sorted(manifests), "large_files": sorted(large),
        "candidates": {k: sorted(v) for k, v in sorted(candidates.items())},
        "assertions": {
            "total": sum(v["assertions"] for v in assertions.values()),
            "by_language": dict(sorted(assertions.items())),
        },
        "confinement": CONFINEMENT,
        "warning": "Candidates are not confirmed findings; assertion counts are textual (comments and strings included). Skips symlinks and refuses unconfined reads.",
        "limitations": [] if CONFINEMENT == "POSIX_DIRFD" else [
            "Reads use path checks (lstat + resolve), not POSIX dirfd confinement: a swap between check and read is possible."],
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
