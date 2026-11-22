import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync, symlinkSync, cpSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { approvedSkills, publicInventory } from "./publication.mjs";

const here = dirname(fileURLToPath(import.meta.url));
function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), "skills-publication-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, "site"));
  mkdirSync(join(root, "example"));
  const raw = "---\nname: example\ndescription: Approved public description\n---\nApproved public body.\n";
  writeFileSync(join(root, "example/SKILL.md"), raw);
  const record = { schemaVersion: 1, skills: { example: { basis: "existing-public", files: {
    "SKILL.md": createHash("sha256").update(raw).digest("hex"),
  } } }, external: [] };
  writeFileSync(join(root, "site/publication.json"), JSON.stringify(record));
  return root;
}

test("unregistered private folders and sidecars never enter public data", (t) => {
  const root = fixture(t);
  mkdirSync(join(root, "private-example"));
  writeFileSync(join(root, "private-example/SKILL.md"), "PRIVATE_SENTINEL");
  writeFileSync(join(root, "example/local.private.md"), "PRIVATE_SENTINEL");
  writeFileSync(join(root, "example/unapproved.md"), "PRIVATE_SENTINEL");
  assert.equal(approvedSkills(root).length, 1);
  assert.deepEqual(approvedSkills(root)[0].supporting, []);
  assert.doesNotMatch(JSON.stringify(publicInventory(root)), /PRIVATE_SENTINEL/);
});

test("unapproved changes fail closed", (t) => {
  const root = fixture(t);
  writeFileSync(join(root, "example/SKILL.md"), "PRIVATE_SENTINEL");
  assert.throws(() => approvedSkills(root), /Unapproved content/);
});

test("symlinked public folders and documents are rejected", (t) => {
  const root = fixture(t);
  const other = join(root, "private");
  mkdirSync(other);
  cpSync(join(root, "example/SKILL.md"), join(other, "SKILL.md"));
  rmSync(join(root, "example"), { recursive: true });
  symlinkSync(other, join(root, "example"));
  assert.throws(() => approvedSkills(root), /symlink/);
  rmSync(join(root, "example"));
  mkdirSync(join(root, "example"));
  symlinkSync(join(other, "SKILL.md"), join(root, "example/SKILL.md"));
  assert.throws(() => approvedSkills(root), /real file/);
});

test("actual build and snapshot ignore poisoned runtime dirs and stale inventory", (t) => {
  const root = fixture(t);
  for (const file of ["build.mjs", "snapshot.mjs", "publication.mjs", "map.config.mjs", "style.css"]) {
    cpSync(join(here, file), join(root, "site", file));
  }
  symlinkSync(join(here, "node_modules"), join(root, "site/node_modules"));
  writeFileSync(join(root, "README.md"), "# Skills\n## Skills\n### Tooling\n- **example** — Public\n");
  writeFileSync(join(root, "site/installed-skills.json"), JSON.stringify({ skills: [{ name: "PRIVATE_SENTINEL", description: "secret" }] }));
  mkdirSync(join(root, "runtime/example"), { recursive: true });
  writeFileSync(join(root, "runtime/example/SKILL.md"), "---\nname: example\ndescription: PRIVATE_SENTINEL\n---\nPRIVATE_SENTINEL");
  mkdirSync(join(root, "private-example"));
  writeFileSync(join(root, "private-example/SKILL.md"), "PRIVATE_SENTINEL");
  const env = { ...process.env, HOME: join(root, "runtime"), SKILLS_SCAN_ROOTS: join(root, "runtime") };
  execFileSync(process.execPath, [join(root, "site/build.mjs")], { env });
  for (const file of ["skills.json", "map/index.html", "index.html", "skills/example/index.html"]) {
    assert.doesNotMatch(readFileSync(join(root, "site/dist", file), "utf8"), /PRIVATE_SENTINEL/);
  }
  assert.equal(existsSync(join(root, "site/dist/skills/private-example")), false);
  execFileSync(process.execPath, [join(root, "site/snapshot.mjs")], { env });
  assert.doesNotMatch(readFileSync(join(root, "site/installed-skills.json"), "utf8"), /PRIVATE_SENTINEL/);
});
