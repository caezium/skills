#!/usr/bin/env python3
"""Public/private skill ownership, explicit completion, and safe session sync.

Only `finish` commits. Session start never infers that dirty work is complete.
Uses the standard library plus Git and (for authenticated GitHub reads) gh.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
DEFAULT_REPO = Path(__file__).resolve().parent.parent
DISCOVERY = {"claude": ".claude/skills", "cursor": ".cursor/skills", "agents": ".agents/skills"}
SKIP = {".git", "__pycache__", ".DS_Store", "node_modules", ".venv"}


class Paused(RuntimeError):
    pass


def run(*args, cwd=None, binary=False, timeout=25):
    result = subprocess.run([str(a) for a in args], cwd=cwd, capture_output=True,
                            text=not binary, timeout=timeout,
                            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"})
    if result.returncode:
        # Do not echo authenticated URLs, remote output, or file contents into hooks.
        raise Paused(f"{Path(str(args[0])).name} {args[1]} failed (exit {result.returncode}); inspect locally")
    return result.stdout if binary else result.stdout.strip()


def git(repo, *args):
    return run("git", "-C", repo, *args)


def read_json(path, default=None):
    return json.loads(path.read_text()) if path.exists() else ({} if default is None else default)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)


def valid_name(name):
    if not NAME.fullmatch(name) or len(name) > 64:
        raise Paused("skill names must be lowercase hyphen-case, at most 64 characters")
    return name


def safe_path(root, relative):
    p = PurePosixPath(relative)
    if p.is_absolute() or not p.parts or any(x in {".", ".."} for x in p.parts):
        raise Paused("invalid relative package path")
    target = root.joinpath(*p.parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise Paused("package path escapes its root")
    return target


def metadata(root, name):
    return root / ".skillmeta" / (valid_name(name) + ".json")


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, DEFAULT_REPO / "bin" / filename)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def check_package(path):
    errors = module("validate_skill", "validate-skill-tree.py").validate_skill(path)
    if errors:
        raise Paused(f"invalid skill {path.name}: " + "; ".join(errors))
    for file in path.rglob("*"):
        if file.name == "local.private.md":
            continue  # An ignored private overlay is not part of this package.
        if file.is_symlink():
            raise Paused(f"package contains a symlink: {file.relative_to(path)}")


def copy_package(source, destination):
    if destination.exists() or destination.is_symlink():
        raise Paused(f"destination already exists: {destination}; edit or customize it explicitly")
    check_package(source)
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns(*SKIP, "*.pyc", ".env", ".env.*", "local.private.md"))


def public_record(path, basis, **extra):
    # Only these approved files may influence the public website.
    files = [path / "SKILL.md"] + sorted(p for p in path.glob("*.md") if p.name != "SKILL.md" and "private" not in p.name)
    for p in files:
        if p.is_symlink():
            raise Paused("public documents cannot be symlinks")
    return {"basis": basis, "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}, **extra}


def dirty_paths(repo):
    changed = run("git", "-C", repo, "diff", "HEAD", "--name-only", "-z", binary=True)
    extra = run("git", "-C", repo, "ls-files", "--others", "--exclude-standard", "-z", binary=True)
    return {p.decode() for p in (changed + extra).split(b"\0") if p}


def git_state(repo, filename):
    common = Path(git(repo, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = repo / common
    return common.resolve() / filename


@contextmanager
def repo_lock(repo):
    with git_state(repo, "skill-sync.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Paused("another skills sync or completion is running")
        yield


def config(repo):
    data = read_json(repo / ".skill-sync.json")
    if data.get("visibility") not in {"public", "private"} or not re.fullmatch(r"[\w.-]+/[\w.-]+", data.get("githubRepo", "")):
        raise Paused(f"missing or invalid .skill-sync.json in {repo}")
    if data.get("branch") != "main":
        raise Paused("only the configured main branch can auto-sync")
    return data


def github_identity(url):
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?", url)
    return match[1] if match else None


def verify_remote(repo, data):
    for args in [("remote", "get-url", "origin"), ("remote", "get-url", "--push", "origin")]:
        if github_identity(git(repo, *args)) != data["githubRepo"]:
            raise Paused("origin does not match the configured GitHub repository")


def github_info(slug):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", slug):
        raise Paused("use a GitHub owner/repository name")
    try:
        return json.loads(run("gh", "api", f"repos/{slug}"))
    except (Paused, FileNotFoundError):
        request = urllib.request.Request(f"https://api.github.com/repos/{slug}", headers={"User-Agent": "skills-sync", "Cache-Control": "no-cache"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise Paused(f"GitHub visibility check failed (HTTP {error.code})")


def github_read(endpoint, binary=False):
    try:
        return run("gh", "api", endpoint, binary=binary, timeout=45)
    except (Paused, FileNotFoundError):
        request = urllib.request.Request("https://api.github.com/" + endpoint, headers={"User-Agent": "skills-sync"})
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                body = response.read()
                return body if binary else body.decode()
        except urllib.error.HTTPError as error:
            raise Paused(f"source access failed (HTTP {error.code}); authenticate to the original repository")


def verify_visibility(repo, data):
    info = github_info(data["githubRepo"])
    if data["visibility"] == "public":
        if info is None or info.get("private") is not False:
            raise Paused("cannot verify the public repository")
    elif info is not None:
        if info.get("private") is not True:
            raise Paused("PRIVATE SYNC BLOCKED: destination is public")
    else:
        # Repository-scoped SSH deploy keys cannot query the authenticated API.
        # Public API 404 + successful authenticated Git access proves this repo
        # exists but is not public. Network errors and other statuses fail closed.
        run("git", "-C", repo, "ls-remote", "--exit-code", "origin", "HEAD")


def on_main(repo, data):
    if git(repo, "branch", "--show-current") != data["branch"]:
        raise Paused("worktree is not on main; finish or move the current work explicitly")
    for state in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD"):
        state_path = Path(git(repo, "rev-parse", "--git-path", state))
        if (state_path if state_path.is_absolute() else repo / state_path).exists():
            raise Paused("Git merge/rebase/cherry-pick is in progress")


def fetch(repo, data):
    verify_remote(repo, data)
    verify_visibility(repo, data)
    git(repo, "fetch", "--quiet", "origin", f"{data['branch']}:refs/remotes/origin/{data['branch']}")


def push_completed(repo, data, receipt):
    head = git(repo, "rev-parse", "HEAD")
    upstream = git(repo, "rev-parse", "origin/main")
    record = read_json(receipt)
    if record.get("head") != head or record.get("parent") != upstream or record.get("githubRepo") != data["githubRepo"]:
        raise Paused("unrecognized or diverged local commits; no automatic push")
    verify_remote(repo, data)
    verify_visibility(repo, data)
    git(repo, "push", "--quiet", "origin", f"{head}:refs/heads/main")
    receipt.unlink(missing_ok=True)


def sync_repo(repo):
    if not repo.exists():
        raise Paused("repository is not installed on this machine")
    with repo_lock(repo):
        data = config(repo)
        on_main(repo, data)
        if git(repo, "status", "--porcelain"):
            raise Paused("unfinished local edits; left untouched")
        fetch(repo, data)
        head, upstream = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "origin/main")
        receipt = git_state(repo, "skill-sync-completed.json")
        if head == upstream:
            receipt.unlink(missing_ok=True)
            return "current"
        # Never rebase or merge divergent work, and never push arbitrary commits.
        counts = git(repo, "rev-list", "--left-right", "--count", "HEAD...origin/main").split()
        if counts[0] == "0":
            git(repo, "merge", "--quiet", "--ff-only", "origin/main")
            receipt.unlink(missing_ok=True)
            return "pulled completed changes"
        push_completed(repo, data, receipt)
        return "pushed previously completed changes"


def scan_secrets(repo, paths):
    # A last-line check, not a guarantee that content is safe to share.
    token = re.compile(rb"-----BEGIN (?:[A-Z ]+)?PRIVATE KEY-----|\b(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{30,}|xox[baprs]-[A-Za-z0-9-]{20,}|sk-[A-Za-z0-9_-]{32,})")
    for rel in paths:
        p = repo / rel
        if not p.is_file():
            continue
        if p.is_symlink() or p.name == ".env" or p.name.startswith(".env.") or p.suffix in {".pem", ".key", ".p12"}:
            raise Paused(f"credential or symlink file cannot be committed: {rel}")
        if token.search(p.read_bytes()):
            raise Paused(f"possible credential in {rel}; keep secrets outside both repositories")


class Skills:
    def __init__(self, public=None, private=None, home=None):
        self.home = Path(home or os.environ.get("SKILLS_TARGET_HOME", Path.home())).resolve()
        self.public = Path(public or os.environ.get("SKILLS_REPO", DEFAULT_REPO)).resolve()
        self.private = Path(private or os.environ.get("SKILLS_PRIVATE_REPO", self.home / "private-skills")).resolve()
        if self.private.is_relative_to(self.public) or self.public.is_relative_to(self.private):
            raise Paused("public and private repositories must be separate directories")

    def publication(self):
        return read_json(self.public / "site/publication.json")

    def cache_path(self, record):
        slug = record["repository"]
        commit = record.get("commit")
        digest = record.get("packageDigest", "")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", slug) or not (commit and re.fullmatch(r"[0-9a-f]{40}", commit) or not commit and re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise Paused("invalid private upstream pin")
        root = self.home / ".local/share/skills/upstreams" / slug.replace("/", "--") / (commit or "installed-" + digest)
        return safe_path(root, record["path"])

    def owners(self):
        owners = {p.parent.name: p.parent for p in self.public.glob("*/SKILL.md") if not p.parent.is_symlink()}
        for p in self.private.glob("*/SKILL.md"):
            name = valid_name(p.parent.name)
            record = read_json(metadata(self.private, name))
            if name in owners and not record.get("overridesPublic"):
                raise Paused(f"{name}: ambiguous public/private ownership; use customize")
            if p.parent.is_symlink():
                raise Paused(f"{name}: private package must be a real directory")
            owners[name] = p.parent
        for meta in (self.private / ".skillmeta").glob("*.json"):
            record = read_json(meta)
            if record.get("kind") == "private-upstream":
                name = valid_name(meta.stem)
                if name in owners:
                    raise Paused(f"{name}: duplicate upstream ownership")
                source = self.cache_path(record)
                if (source / "SKILL.md").is_file():
                    if record.get("packageDigest") and module("hash_upstream", "hash-skill-tree.py").digest_tree(source) != record["packageDigest"]:
                        raise Paused(f"{name}: installed private upstream differs from its recorded snapshot")
                    owners[name] = source
        return owners

    def link(self, target="all"):
        owners, collisions = self.owners(), []
        def link_one(source, destination):
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists() and not destination.is_symlink():
                collisions.append(str(destination))
                return
            if destination.is_symlink():
                if destination.resolve() == source.resolve():
                    return
                destination.unlink()
            destination.symlink_to(source)
        for agent, relative in DISCOVERY.items():
            if target not in {"all", agent}:
                continue
            directory = self.home / relative
            for name, source in owners.items():
                link_one(source, directory / name)
            for p in directory.glob("*"):
                if p.is_symlink() and not p.exists() and any(p.resolve().is_relative_to(r) for r in (self.public, self.private)):
                    p.unlink()
            if agent in {"claude", "cursor"}:
                for p in (self.public / "commands").glob("*.md"):
                    link_one(p, self.home / ("." + agent) / "commands" / p.name)
            conf = {"claude": ("CLAUDE.md", ".claude/CLAUDE.md"), "agents": ("AGENTS.md", ".codex/AGENTS.md")}.get(agent)
            if conf and (self.public / "config" / conf[0]).is_file():
                link_one(self.public / "config" / conf[0], self.home / conf[1])
        for p in (self.private / "overlays").glob("*/local.private.md"):
            name = valid_name(p.parent.name)
            if (self.public / name / "SKILL.md").is_file():
                link_one(p, self.public / name / p.name)
        if collisions:
            raise Paused("preserved real-path collisions: " + ", ".join(collisions))
        return f"linked {len(owners)} skills ({target})"

    def install(self, source, name=None, customize=False):
        source = Path(source).resolve()
        name = valid_name(name or source.name)
        if source.name != name:
            raise Paused("folder and frontmatter name must match; rename in a staging directory first")
        if not (self.private / ".git").exists():
            raise Paused("clone the private repository first")
        if metadata(self.private, name).exists():
            raise Paused("skill already has a private owner; review an update instead of replacing its provenance")
        if (self.public / name).exists() and not customize:
            raise Paused("public name already exists; use customize for a private override")
        copy_package(source, self.private / name)
        write_json(metadata(self.private, name), {"kind": "private", "overridesPublic": customize,
                   "origin": "local-or-authored", "visibility": "private"})
        return self.link()

    def finish(self, name, message, public=False, overlay=False):
        name = valid_name(name)
        repo = self.private if overlay else (self.public if public else (self.private if metadata(self.private, name).exists() or (self.private / name / "SKILL.md").exists() else self.public))
        with repo_lock(repo):
            data = config(repo)
            on_main(repo, data)
            if git(repo, "diff", "--cached", "--name-only"):
                raise Paused("index already has staged work; left untouched")
            allowed = {f".skillmeta/{name}.json"}
            if overlay:
                allowed = {f"overlays/{name}/local.private.md"}
            if data["visibility"] == "public":
                allowed |= {"skills.lock.json", "site/publication.json", "site/installed-skills.json"}
            changed = dirty_paths(repo)
            if any(p not in allowed and not p.startswith(name + "/") for p in changed):
                raise Paused("unrelated unfinished edits in this repository; no commit made")
            fetch(repo, data)
            if git(repo, "rev-parse", "HEAD") != git(repo, "rev-parse", "origin/main"):
                raise Paused("local and remote commits differ; sync a clean checkout first")
            external = read_json(metadata(repo, name)).get("kind") == "private-upstream"
            if overlay:
                if not (repo / f"overlays/{name}/local.private.md").is_file():
                    raise Paused("private overlay does not exist")
            elif not external:
                check_package(repo / name)
            if data["visibility"] == "public":
                catalog = self.publication()
                entry = catalog.get("skills", {}).get(name)
                if not entry:
                    raise Paused("unregistered skill; local/authored skills are private until explicit publication")
                catalog["skills"][name] = public_record(repo / name, entry["basis"], **{k: v for k, v in entry.items() if k not in {"basis", "files"}})
                write_json(repo / "site/publication.json", catalog)
                # Preserve source pins and overlay descriptions; only refresh content.
                lock = read_json(repo / "skills.lock.json")
                for item in lock.get("skills", []):
                    if item["name"] == name:
                        item["content"]["value"] = module("hash_skill", "hash-skill-tree.py").digest_tree(repo / name)
                        item["lastCheckedAt"] = datetime.now(timezone.utc).isoformat()
                write_json(repo / "skills.lock.json", lock)
                run("node", repo / "site/snapshot.mjs")
                run("npm", "--prefix", repo / "site", "run", "check", timeout=90)
            changed = dirty_paths(repo)
            if not changed:
                return "nothing to commit"
            if any(p not in allowed and not p.startswith(name + "/") for p in changed):
                raise Paused("unrelated edits appeared during validation; no commit made")
            if git(repo, "diff", "--cached", "--name-only"):
                raise Paused("index changed during validation; left untouched")
            scan_secrets(repo, changed)
            # Literal paths; no shell expansion and no `git add .`.
            git(repo, "add", "--", *sorted(changed))
            parent = git(repo, "rev-parse", "HEAD")
            git(repo, "commit", "--quiet", "-m", message)
            head = git(repo, "rev-parse", "HEAD")
            receipt = git_state(repo, "skill-sync-completed.json")
            write_json(receipt, {"head": head, "parent": parent, "githubRepo": data["githubRepo"]})
            push_completed(repo, data, receipt)
            return f"completed and pushed {name} ({head[:12]})"

    def publish(self, name, approved):
        if not approved:
            raise Paused("publication requires explicit user approval; then pass --approved")
        name = valid_name(name)
        source, destination = self.private / name, self.public / name
        # Publishing a private upstream is never inferred from install permission.
        record = read_json(metadata(self.private, name))
        if record.get("kind") == "private-upstream":
            raise Paused("keep company-owned packages in their original private upstream")
        if destination.exists():
            if destination.is_symlink():
                raise Paused("public package is a symlink; reconcile it explicitly")
            if any(p.startswith(name + "/") for p in dirty_paths(self.public)):
                raise Paused("public package has unfinished edits; publication cannot overwrite them")
            # Preserve even ignored local sidecars in a machine-local backup.
            check_package(source)
            backup = self.home / ".skill-backups" / ("publish-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")) / name
            backup.parent.mkdir(parents=True)
            destination.rename(backup)
            try:
                copy_package(source, destination)
            except Exception:
                if destination.exists():
                    shutil.rmtree(destination)
                backup.rename(destination)
                raise
        else:
            copy_package(source, destination)
        catalog = self.publication()
        catalog["skills"][name] = public_record(destination, "explicit-publication")
        write_json(self.public / "site/publication.json", catalog)
        record["overridesPublic"] = True
        write_json(metadata(self.private, name), record)
        self.record_public_lock(name)
        return "public copy prepared; review it, then finish each repository's change separately"

    def record_public_lock(self, name, upstream=None):
        run("python3", self.public / "bin/record-skill-state.py", "--repo", self.public,
            "record", "--name", name, "--kind", "custom", "--source-id", "personal", "--update-policy", "personal-repo",
            "--notes", "Publication provenance is recorded in site/publication.json.")
        if upstream:
            lock_path = self.public / "skills.lock.json"
            lock = read_json(lock_path)
            source_id = "github-" + upstream["repository"].replace("/", "--") + "-" + upstream["commit"][:12]
            timestamp = datetime.now(timezone.utc).isoformat()
            lock["sources"][source_id] = {
                "kind": "git", "label": upstream["repository"], "repo": upstream["repository"],
                "url": "https://github.com/" + upstream["repository"] + ".git",
                "branch": upstream["branch"], "pinnedCommit": upstream["commit"],
                "pinBasis": "audited-remote-snapshot", "lastCheckedAt": timestamp,
            }
            entry = next(s for s in lock["skills"] if s["name"] == name)
            entry.update(kind="vendored", sourceId=source_id, sourcePath=upstream["path"],
                         updatePolicy="reviewed-source-update")
            write_json(lock_path, lock)

    def install_github(self, slug, path, ref="HEAD"):
        info = github_info(slug)
        if info is None:
            raise Paused("GitHub source is inaccessible; authenticate to install private upstreams")
        public = info.get("private") is False
        path = str(PurePosixPath(path))
        name = valid_name(PurePosixPath(path).name)
        commit_ref = info["default_branch"] if ref == "HEAD" else ref
        commit = json.loads(github_read(f"repos/{slug}/commits/{commit_ref}"))["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise Paused("invalid source commit")
        record = {"repository": slug, "commit": commit, "path": path, "branch": info["default_branch"]}
        destination = self.public / name if public else self.cache_path(record)
        if destination.exists() or metadata(self.private, name).exists():
            raise Paused("skill is already installed; review an update instead")
        with tempfile.TemporaryDirectory(prefix="skill-source-") as temp:
            extracted = Path(temp) / name
            self.download_package(record, extracted)
            copy_package(extracted, destination)
        if public:
            catalog = self.publication()
            catalog["skills"][name] = public_record(destination, "verified-public-upstream", upstream=record)
            write_json(self.public / "site/publication.json", catalog)
            self.record_public_lock(name, record)
        else:
            write_json(metadata(self.private, name), {"kind": "private-upstream", "visibility": "private",
                       "packageDigest": module("hash_upstream", "hash-skill-tree.py").digest_tree(destination), **record})
        return self.link()

    def download_package(self, record, destination):
        if not record.get("commit"):
            raise Paused("legacy installed snapshot has no verified commit; restore the recorded copy or review the original upstream")
        prefix = PurePosixPath(record["path"])
        if prefix.is_absolute() or ".." in prefix.parts:
            raise Paused("invalid upstream package path")
        archive = github_read(f"repos/{record['repository']}/tarball/{record['commit']}", binary=True)
        destination.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar.getmembers():
                parts = PurePosixPath(member.name).parts[1:]
                if len(parts) == 1 and member.isfile() and parts[0].upper() in {"LICENSE", "LICENSE.MD", "LICENSE.TXT", "COPYING", "NOTICE"}:
                    (destination / ("UPSTREAM-" + parts[0])).write_bytes(tar.extractfile(member).read())
                if parts[:len(prefix.parts)] != prefix.parts:
                    continue
                remainder = parts[len(prefix.parts):]
                if not remainder or any(p in SKIP for p in remainder):
                    continue
                target = safe_path(destination, "/".join(remainder))
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(tar.extractfile(member).read())
                    target.chmod(0o755 if member.mode & 0o111 else 0o644)
                else:
                    raise Paused("upstream package contains links or special files; inspect before installing")
        check_package(destination)

    def ensure_upstreams(self):
        for meta in (self.private / ".skillmeta").glob("*.json"):
            record = read_json(meta)
            if record.get("kind") != "private-upstream":
                continue
            destination = self.cache_path(record)
            if (destination / "SKILL.md").exists():
                continue
            try:
                with tempfile.TemporaryDirectory(prefix="skill-upstream-") as temp:
                    stage = Path(temp) / valid_name(meta.stem)
                    self.download_package(record, stage)
                    copy_package(stage, destination)
            except (Paused, OSError, subprocess.TimeoutExpired) as error:
                print(f"UPSTREAM PAUSED {meta.stem}: {error}", file=sys.stderr)

    def session_start(self):
        for repo in (self.public, self.private):
            try:
                print(f"{repo.name}: {sync_repo(repo)}")
            except (Paused, OSError, subprocess.TimeoutExpired) as error:
                print(f"{repo.name}: PAUSED — {error}")
        self.ensure_upstreams()
        print(self.link())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("session-start")
    link = sub.add_parser("link")
    link.add_argument("target", choices=["all", *DISCOVERY], nargs="?", default="all")
    install = sub.add_parser("install", help="local/authored/pasted sources default to private")
    install.add_argument("source", type=Path)
    customize = sub.add_parser("customize", help="make a private override of a public skill")
    customize.add_argument("name")
    upstream = sub.add_parser("install-github", help="verified public repo -> public; private repo -> pinned external cache")
    upstream.add_argument("repository")
    upstream.add_argument("--path", required=True)
    upstream.add_argument("--ref", default="HEAD")
    finish = sub.add_parser("finish", help="call only when this approved skill change is complete")
    finish.add_argument("name")
    finish.add_argument("-m", "--message", required=True)
    finish.add_argument("--public", action="store_true", help="finish an explicitly published public copy when a private override also exists")
    finish.add_argument("--overlay", action="store_true", help="finish a private configuration sidecar")
    publish = sub.add_parser("publish", help="explicit publication; never called automatically")
    publish.add_argument("name")
    publish.add_argument("--approved", action="store_true")
    args = parser.parse_args()
    skills = Skills()
    try:
        if args.command == "session-start":
            skills.session_start()
            return 0
        if args.command == "link":
            result = skills.link(args.target)
        elif args.command == "install":
            result = skills.install(args.source)
        elif args.command == "customize":
            result = skills.install(skills.public / valid_name(args.name), customize=True)
        elif args.command == "install-github":
            result = skills.install_github(args.repository, args.path, args.ref)
        elif args.command == "finish":
            if args.public and args.overlay:
                raise Paused("--public and --overlay are mutually exclusive")
            result = skills.finish(args.name, args.message, args.public, args.overlay)
        else:
            result = skills.publish(args.name, args.approved)
        print(result)
        return 0
    except (Paused, OSError, subprocess.TimeoutExpired, ValueError) as error:
        print(f"PAUSED: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
