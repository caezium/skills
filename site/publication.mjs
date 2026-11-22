// The catalog is an explicit publication decision, never a scan of agent installs.
import { createHash } from "node:crypto";
import { readFileSync, lstatSync } from "node:fs";
import { join } from "node:path";
import matter from "gray-matter";

const SLUG = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const FILE = /^[A-Za-z0-9_.-]+\.md$/;
const BASES = new Set(["existing-public", "explicit-publication", "verified-public-upstream"]);

export function catalog(repo) {
  const data = JSON.parse(readFileSync(join(repo, "site/publication.json"), "utf8"));
  if (data.schemaVersion !== 1 || !data.skills || !Array.isArray(data.external)) {
    throw new Error("Invalid publication catalog");
  }
  return data;
}

export function approvedSkills(repo, data = catalog(repo)) {
  return Object.entries(data.skills).sort(([a], [b]) => a.localeCompare(b)).map(([slug, entry]) => {
    if (!SLUG.test(slug) || !BASES.has(entry.basis) || !entry.files?.["SKILL.md"]) {
      throw new Error(`Invalid public skill entry: ${slug}`);
    }
    const directory = join(repo, slug);
    if (!lstatSync(directory).isDirectory() || lstatSync(directory).isSymbolicLink()) {
      throw new Error(`Public skill directory must not be a symlink: ${slug}`);
    }
    let raw;
    const supporting = [];
    for (const [file, expected] of Object.entries(entry.files)) {
      if (!FILE.test(file) || file === "local.private.md" || file.includes("private")) {
        throw new Error(`Invalid public document: ${slug}/${file}`);
      }
      const path = join(directory, file);
      if (!lstatSync(path).isFile() || lstatSync(path).isSymbolicLink()) {
        throw new Error(`Public document must be a real file: ${slug}/${file}`);
      }
      const bytes = readFileSync(path);
      if (createHash("sha256").update(bytes).digest("hex") !== expected) {
        throw new Error(`Unapproved content in ${slug}/${file}; finish the reviewed public change first`);
      }
      if (file === "SKILL.md") raw = bytes.toString("utf8");
      else supporting.push(file);
    }
    return { slug, raw, supporting: supporting.sort() };
  });
}

export function publicInventory(repo, data = catalog(repo)) {
  // External metadata is reviewed, never refreshed from private runtime copies.
  const external = data.external.map((entry) => {
    if (entry.basis !== "existing-public" && entry.basis !== "explicit-publication") {
      throw new Error("Unapproved external inventory metadata");
    }
    return { name: entry.name, description: entry.description, sources: entry.sources, copies: entry.copies };
  });
  const byName = new Map(external.map((s) => [s.name.toLowerCase(), s]));
  for (const { slug, raw } of approvedSkills(repo, data)) {
    const { data: meta } = matter(raw);
    const name = String(meta.name || slug);
    byName.set(name.toLowerCase(), { name,
      description: String(meta.description || "").replace(/\s+/g, " ").trim(),
      sources: ["personal"], copies: 1 });
  }
  return [...byName.values()].sort((a, b) => a.name.localeCompare(b.name, "en", { sensitivity: "base" }));
}
