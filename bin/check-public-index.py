#!/usr/bin/env python3
"""Check the staged public tree, including blobs that differ from working files."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def git(*args):
    return subprocess.check_output(["git", *args])


def check():
    os.chdir(git("rev-parse", "--show-toplevel").decode().strip())
    paths = {p.decode() for p in git("ls-files", "-z").split(b"\0") if p}
    catalog = json.loads(git("show", ":site/publication.json"))
    skills = catalog["skills"]
    errors = []
    for path in paths:
        parts = Path(path).parts
        if len(parts) == 2 and parts[1] == "SKILL.md" and parts[0] not in skills:
            errors.append(f"unclassified skill: {parts[0]}; install private or explicitly publish")
        if Path(path).name == "local.private.md" or ".skillmeta" in parts or "overlays" == parts[0]:
            errors.append(f"private material in public index: {path}")
    for name, record in skills.items():
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or record.get("basis") not in {"existing-public", "explicit-publication", "verified-public-upstream"}:
            errors.append("invalid publication record")
            continue
        for file, digest in record["files"].items():
            if "/" in file or "private" in file or not file.endswith(".md"):
                errors.append("invalid public document path")
                continue
            path = f"{name}/{file}"
            if path not in paths or hashlib.sha256(git("show", ":" + path)).hexdigest() != digest:
                errors.append(f"unapproved public content: {path}; complete the reviewed change with skillctl finish")
    token = re.compile(rb"-----BEGIN (?:[A-Z ]+)?PRIVATE KEY-----|\b(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{30,}|xox[baprs]-[A-Za-z0-9-]{20,}|sk-[A-Za-z0-9_-]{32,})")
    changed = git("diff", "--cached", "--name-only", "--diff-filter=ACM", "-z").split(b"\0")
    for raw in changed:
        if not raw:
            continue
        path = raw.decode()
        p = Path(path)
        if p.name == ".env" or p.name.startswith(".env.") or p.suffix in {".pem", ".key", ".p12"}:
            errors.append(f"credential file: {path}")
        elif token.search(git("show", ":" + path)):
            errors.append(f"possible credential: {path}")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("Public index: classified packages and approved content verified.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(check())
    except (KeyError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Cannot verify public index: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
