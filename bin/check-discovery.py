#!/usr/bin/env python3
"""Read-only check of public, private and override discovery ownership."""
import sys
from skillctl import Skills, DISCOVERY, Paused

def main():
    skills = Skills()
    failures = 0
    for name, source in skills.owners().items():
        for relative in DISCOVERY.values():
            link = skills.home / relative / name
            if not link.is_symlink() or link.resolve() != source.resolve() or not link.exists():
                print(f"ATTN discovery owner mismatch: {link}")
                failures += 1
        legacy = skills.home / ".codex/skills" / name
        if legacy.exists() or legacy.is_symlink():
            print(f"ATTN duplicate legacy Codex skill: {legacy}")
            failures += 1
    print(f"Discovery check: {failures} issue(s)")
    return 3 if failures else 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except Paused as error:
        print(error, file=sys.stderr)
        sys.exit(3)
