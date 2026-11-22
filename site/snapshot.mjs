// Refresh only the approved public inventory; never scan runtime directories.
import { readFileSync, existsSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { publicInventory } from "./publication.mjs";

const site = dirname(fileURLToPath(import.meta.url));
const output = join(site, "installed-skills.json");
const skills = publicInventory(join(site, ".."));
const current = existsSync(output) ? JSON.parse(readFileSync(output, "utf8")) : {};
if (JSON.stringify(current.skills) === JSON.stringify(skills)) {
  console.log(`Public inventory already current (${skills.length} skills).`);
} else {
  writeFileSync(output, JSON.stringify({ schemaVersion: 1, updatedAt: new Date().toISOString(), skills }, null, 2) + "\n");
  console.log(`Updated public inventory (${skills.length} skills).`);
}
