#!/usr/bin/env python3
"""Install the shared Claude guardrail and deterministic session-start sync."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess


DEFAULT_REPO = Path(__file__).resolve().parent.parent
SYNC_ALL = "~/skills/bin/sync.sh all"
SYNC_CLAUDE = "~/skills/bin/sync.sh claude"
SESSION_SYNC = "~/skills/bin/session-start.sh"
GUARDRAIL_COMMAND = "~/.claude/hooks/block-dangerous-git.sh"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    parser.add_argument(
        "--target-home",
        type=Path,
        default=Path(os.environ.get("SKILLS_TARGET_HOME", Path.home())),
    )
    parser.add_argument("--backup-label")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    repo = args.repo.resolve()
    target_home = args.target_home.resolve()
    settings_path = target_home / ".claude" / "settings.json"
    hook_path = target_home / ".claude" / "hooks" / "block-dangerous-git.sh"
    source_hook = repo / "git-guardrails-claude-code" / "scripts" / "block-dangerous-git.sh"
    if not source_hook.is_file():
        raise SystemExit(f"missing guardrail source: {source_hook}")

    data = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.exists() else {}
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise SystemExit(f"hooks must be an object in {settings_path}")

    session_start = hooks.setdefault("SessionStart", [])
    if not isinstance(session_start, list):
        raise SystemExit(f"hooks.SessionStart must be an array in {settings_path}")
    has_sync_all = False
    for entry in session_start:
        for hook in entry.get("hooks", []):
            if hook.get("command") in {SYNC_CLAUDE, SYNC_ALL}:
                hook["command"] = SESSION_SYNC
            if hook.get("command") == SESSION_SYNC:
                hook["timeout"] = 120
                has_sync_all = True
    if not has_sync_all:
        session_start.insert(0, {"hooks": [{"type": "command", "command": SESSION_SYNC, "timeout": 120}]})

    cursor_path = target_home / ".cursor/hooks.json"
    cursor = json.loads(cursor_path.read_text()) if cursor_path.exists() else {"version": 1}
    cursor_start = cursor.setdefault("hooks", {}).setdefault("sessionStart", [])
    cursor_command = str(repo / "bin/session-start.sh") + " cursor"
    if not any(h.get("command") == cursor_command for h in cursor_start):
        cursor_start.append({"command": cursor_command, "timeout": 120})

    pre_tool = hooks.setdefault("PreToolUse", [])
    if not isinstance(pre_tool, list):
        raise SystemExit(f"hooks.PreToolUse must be an array in {settings_path}")
    if not any(
        hook.get("command") == GUARDRAIL_COMMAND
        for entry in pre_tool
        for hook in entry.get("hooks", [])
    ):
        pre_tool.append(
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": GUARDRAIL_COMMAND}],
            }
        )

    if not args.apply:
        print(f"WOULD WRITE {settings_path}")
        print(f"WOULD INSTALL {hook_path}")
        print(f"WOULD WRITE {cursor_path} and chain the public Git commit guard")
        print("Run again with --apply to configure this machine.")
        return 3

    label = args.backup_label or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_root = target_home / ".skill-backups" / f"machine-config-{label}"
    backup_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup_root.chmod(0o700)
    if settings_path.exists():
        destination = backup_root / ".claude" / "settings.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(settings_path, destination)
    if hook_path.exists():
        destination = backup_root / ".claude" / "hooks" / hook_path.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(hook_path, destination)
    if cursor_path.exists():
        destination = backup_root / ".cursor/hooks.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cursor_path, destination)

    hook_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_hook, hook_path)
    hook_path.chmod(hook_path.stat().st_mode | 0o111)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = settings_path.with_name(f"{settings_path.name}.skills-config-tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, settings_path)
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_path.write_text(json.dumps(cursor, indent=2) + "\n")

    # Chain a pre-existing commit hook instead of replacing its behavior.
    git_hook = Path(subprocess.check_output(["git", "-C", str(repo), "rev-parse", "--git-path", "hooks/pre-commit"], text=True).strip())
    if not git_hook.is_absolute():
        git_hook = repo / git_hook
    old_hook = git_hook.with_name("pre-commit.before-skills-privacy")
    marker = "# managed-skills-publication-guard"
    existing = git_hook.read_text() if git_hook.exists() else ""
    if marker not in existing:
        if git_hook.exists():
            if old_hook.exists():
                raise SystemExit("previous commit-hook backup exists; reconcile it manually")
            git_hook.rename(old_hook)
        git_hook.parent.mkdir(parents=True, exist_ok=True)
        git_hook.write_text("#!/bin/sh\n" + marker + "\nset -e\n" +
                           "python3 " + shlex.quote(str(repo / "bin/check-public-index.py")) + "\n" +
                           "if [ -x " + shlex.quote(str(old_hook)) + " ]; then exec " + shlex.quote(str(old_hook)) + ' "$@"; fi\n')
        git_hook.chmod(0o755)
    print(f"BACKUP {backup_root}")
    print(f"RESULT configured Claude, Cursor and public Git guard for {repo}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
