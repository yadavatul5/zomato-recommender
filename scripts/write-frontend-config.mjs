import { writeFileSync } from "node:fs";

const apiBase = (process.env.API_BASE_URL || "").replace(/\/$/, "");
const contents = `window.AURELIA_API_BASE = ${JSON.stringify(apiBase)};\n`;
writeFileSync(new URL("../frontend/static/config.js", import.meta.url), contents);
console.log(apiBase ? `Frontend API base: ${apiBase}` : "Frontend API base: same origin");
