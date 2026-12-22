// node bake/shell.mjs WORK: the scan's shell and strip paths for the bake.
// WORK/room.json is private, and so is everything written here.
import { readFileSync, writeFileSync } from "node:fs";
import { buildShell } from "../shell.js";
import { INSTALLATION } from "../installation.js";

const work = process.argv[2];
const scan = JSON.parse(readFileSync(work + "/room.json", "utf8"));
writeFileSync(work + "/shell.json", JSON.stringify(buildShell(scan)));
writeFileSync(work + "/fixtures.json", JSON.stringify(INSTALLATION.fixtures));
