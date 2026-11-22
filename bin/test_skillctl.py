import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import skillctl as ctl


def command(*args, cwd=None):
    return subprocess.check_output([str(a) for a in args], cwd=cwd, stderr=subprocess.DEVNULL, text=True).strip()


def package(root, name="example", text="Safe example"):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {text}\n---\n{text}\n")
    return folder


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.origin = self.root / "remote.git"
        command("git", "init", "--bare", "--initial-branch=main", self.origin)
        seed = self.root / "seed"
        command("git", "init", "--initial-branch=main", seed)
        self.identity(seed)
        ctl.write_json(seed / ".skill-sync.json", {"visibility": "private", "githubRepo": "example/private-skills", "branch": "main"})
        package(seed)
        command("git", "add", ".", cwd=seed)
        command("git", "commit", "-m", "Initial", cwd=seed)
        command("git", "remote", "add", "origin", self.origin, cwd=seed)
        command("git", "push", "origin", "main", cwd=seed)
        self.a, self.b = self.root / "a", self.root / "b"
        for directory in (self.a, self.b):
            command("git", "clone", self.origin, directory)
            self.identity(directory)
        self.public = self.root / "public"
        self.public.mkdir()
        ctl.write_json(self.public / "site/publication.json", {"schemaVersion": 1, "skills": {}, "external": []})
        self.home = self.root / "home"
        self.skills = ctl.Skills(public=self.public, private=self.a, home=self.home)
        # Local bare remotes exercise real Git; only GitHub access is mocked.
        for name in ("verify_remote", "verify_visibility"):
            mock = patch.object(ctl, name)
            mock.start()
            self.addCleanup(mock.stop)

    def identity(self, directory):
        command("git", "config", "user.name", "Test", cwd=directory)
        command("git", "config", "user.email", "test@example.invalid", cwd=directory)

    def edit(self, repo, text="Improved"):
        with (repo / "example/SKILL.md").open("a") as f:
            f.write(text + "\n")

    def head(self, repo):
        return command("git", "rev-parse", "HEAD", cwd=repo)

    def test_finish_and_pull_between_two_machines(self):
        self.edit(self.a)
        self.skills.finish("example", "Improve example")
        self.assertNotEqual(self.head(self.a), self.head(self.b))
        self.assertEqual(ctl.sync_repo(self.b), "pulled completed changes")
        self.assertEqual(self.head(self.a), self.head(self.b))

    def test_startup_never_commits_dirty_work(self):
        head = self.head(self.a)
        self.edit(self.a)
        with self.assertRaisesRegex(ctl.Paused, "unfinished"):
            ctl.sync_repo(self.a)
        self.assertEqual(head, self.head(self.a))

    def test_finish_refuses_unrelated_and_staged_work(self):
        self.edit(self.a)
        (self.a / "unfinished.txt").write_text("not approved")
        with self.assertRaisesRegex(ctl.Paused, "unrelated"):
            self.skills.finish("example", "Update")
        (self.a / "unfinished.txt").unlink()
        command("git", "add", "example", cwd=self.a)
        with self.assertRaisesRegex(ctl.Paused, "staged"):
            self.skills.finish("example", "Update")

    def test_arbitrary_local_commit_is_not_auto_pushed(self):
        self.edit(self.a)
        command("git", "commit", "-am", "Not marked complete", cwd=self.a)
        with self.assertRaisesRegex(ctl.Paused, "unrecognized"):
            ctl.sync_repo(self.a)
        self.assertNotEqual(self.head(self.a), self.head(self.b))

    def test_interrupted_push_retries_only_exact_completed_commit(self):
        self.edit(self.a)
        with patch.object(ctl, "push_completed", side_effect=ctl.Paused("offline")):
            with self.assertRaisesRegex(ctl.Paused, "offline"):
                self.skills.finish("example", "Completed offline")
        self.assertTrue(ctl.git_state(self.a, "skill-sync-completed.json").exists())
        self.assertEqual(ctl.sync_repo(self.a), "pushed previously completed changes")
        ctl.sync_repo(self.b)
        self.assertEqual(self.head(self.a), self.head(self.b))

    def test_divergence_preserves_both_histories(self):
        self.edit(self.a, "Machine A")
        with patch.object(ctl, "push_completed", side_effect=ctl.Paused("offline")):
            with self.assertRaises(ctl.Paused):
                self.skills.finish("example", "A")
        self.edit(self.b, "Machine B")
        ctl.Skills(public=self.public, private=self.b, home=self.home).finish("example", "B")
        a, b = self.head(self.a), self.head(self.b)
        with self.assertRaisesRegex(ctl.Paused, "diverged"):
            ctl.sync_repo(self.a)
        self.assertEqual((a, b), (self.head(self.a), self.head(self.b)))

    def test_wrong_branch_pauses(self):
        command("git", "switch", "-c", "unfinished", cwd=self.a)
        with self.assertRaisesRegex(ctl.Paused, "not on main"):
            ctl.sync_repo(self.a)

    def test_private_default_and_override(self):
        source = package(self.root / "new", "new-skill")
        self.skills.install(source)
        self.assertFalse((self.public / "new-skill").exists())
        self.assertEqual((self.home / ".agents/skills/new-skill").resolve(), self.a / "new-skill")
        public = package(self.public, "shared-name")
        with self.assertRaisesRegex(ctl.Paused, "already exists"):
            self.skills.install(public)
        self.skills.install(public, customize=True)
        self.assertEqual((self.home / ".agents/skills/shared-name").resolve(), self.a / "shared-name")
        self.assertTrue((self.public / "shared-name/SKILL.md").exists())

    def test_real_collision_is_preserved(self):
        collision = package(self.home / ".agents/skills", "example", "existing data")
        with self.assertRaisesRegex(ctl.Paused, "collisions"):
            self.skills.link()
        self.assertIn("existing data", (collision / "SKILL.md").read_text())

    def test_private_overlays_are_linked_not_copied(self):
        package(self.public, "vault")
        overlay = self.a / "overlays/vault/local.private.md"
        overlay.parent.mkdir(parents=True)
        overlay.write_text("private configuration")
        self.skills.link()
        self.assertTrue((self.public / "vault/local.private.md").is_symlink())
        self.assertEqual((self.public / "vault/local.private.md").resolve(), overlay)
        self.skills.finish("vault", "Update private configuration", overlay=True)
        ctl.sync_repo(self.b)
        self.assertEqual((self.b / "overlays/vault/local.private.md").read_text(), "private configuration")

    def test_symlink_in_package_rejected(self):
        source = package(self.root / "source", "another")
        (source / "escape").symlink_to(self.a)
        with self.assertRaisesRegex(ctl.Paused, "symlink"):
            self.skills.install(source)

    def test_secret_is_not_committed(self):
        (self.a / "example/key.txt").write_text("-----BEGIN " + "OPENSSH PRIVATE KEY-----")
        with self.assertRaisesRegex(ctl.Paused, "credential"):
            self.skills.finish("example", "Oops")
        self.assertEqual(self.head(self.a), self.head(self.b))

    def test_repos_sync_independently(self):
        self.edit(self.b)
        ctl.Skills(public=self.public, private=self.b, home=self.home).finish("example", "B")
        # Public root isn't a Git repo, but private updates must still arrive.
        self.skills.session_start()
        self.assertEqual(self.head(self.a), self.head(self.b))

    def test_verified_public_upstream_enters_public_catalog(self):
        def download(record, destination):
            package(destination.parent, destination.name)
        with patch.object(ctl, "github_info", return_value={"private": False, "default_branch": "main"}), \
             patch.object(ctl, "github_read", return_value=json.dumps({"sha": "a" * 40})), \
             patch.object(self.skills, "download_package", side_effect=download), \
             patch.object(self.skills, "record_public_lock"):
            self.skills.install_github("owner/public", "skills/from-upstream")
        self.assertTrue((self.public / "from-upstream/SKILL.md").exists())
        self.assertFalse((self.a / "from-upstream").exists())
        record = self.skills.publication()["skills"]["from-upstream"]
        self.assertEqual(record["basis"], "verified-public-upstream")
        self.assertEqual(record["upstream"]["commit"], "a" * 40)

    def test_private_upstream_records_pointer_not_company_files(self):
        def download(record, destination):
            package(destination.parent, destination.name)
        with patch.object(ctl, "github_info", return_value={"private": True, "default_branch": "main"}), \
             patch.object(ctl, "github_read", return_value=json.dumps({"sha": "b" * 40})), \
             patch.object(self.skills, "download_package", side_effect=download):
            self.skills.install_github("company/private", "skills/private-upstream")
        self.assertFalse((self.public / "private-upstream").exists())
        self.assertFalse((self.a / "private-upstream").exists())
        record = ctl.read_json(ctl.metadata(self.a, "private-upstream"))
        self.assertTrue((self.skills.cache_path(record) / "SKILL.md").exists())
        self.assertNotIn("private-upstream", self.skills.publication()["skills"])
        with self.assertRaisesRegex(ctl.Paused, "private owner"):
            self.skills.install(self.skills.cache_path(record))

    def test_publish_requires_explicit_approval(self):
        with self.assertRaisesRegex(ctl.Paused, "explicit user approval"):
            self.skills.publish("example", False)
        with patch.object(self.skills, "record_public_lock"):
            self.skills.publish("example", True)
        self.assertTrue((self.public / "example/SKILL.md").exists())
        self.assertTrue(ctl.read_json(ctl.metadata(self.a, "example"))["overridesPublic"])


class PrivacyTest(unittest.TestCase):
    def test_public_destination_rejected_for_private_repo(self):
        with patch.object(ctl, "github_info", return_value={"private": False}):
            with self.assertRaisesRegex(ctl.Paused, "destination is public"):
                ctl.verify_visibility(Path("."), {"visibility": "private", "githubRepo": "x/y"})

    def test_deploy_key_visibility_requires_positive_git_access(self):
        with patch.object(ctl, "github_info", return_value=None), patch.object(ctl, "run", side_effect=ctl.Paused("no Git access")):
            with self.assertRaisesRegex(ctl.Paused, "no Git access"):
                ctl.verify_visibility(Path("."), {"visibility": "private", "githubRepo": "x/y"})

    def test_remote_identity(self):
        for url in ("https://github.com/owner/repo.git", "git@github.com:owner/repo.git", "ssh://git@github.com/owner/repo"):
            self.assertEqual(ctl.github_identity(url), "owner/repo")
        self.assertIsNone(ctl.github_identity("https://github.com.evil.invalid/owner/repo"))


if __name__ == "__main__":
    unittest.main()
