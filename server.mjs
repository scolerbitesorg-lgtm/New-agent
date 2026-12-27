import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { startGateway } from "./gateway/src/index.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function loadDotenv(envPath) {
  if (!fs.existsSync(envPath)) return;
  for (const raw of fs.readFileSync(envPath, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const idx = line.indexOf("=");
    const key = line.slice(0, idx).trim();
    const val = line.slice(idx + 1).trim().replace(/^["']|["']$/g, "");
    if (key && !(key in process.env)) {
      process.env[key] = val;
    }
  }
}

loadDotenv(path.join(__dirname, ".env"));

const host = process.env.HOST || "0.0.0.0";
const port = Number(process.env.PORT || process.env.DEFAULT_APP_PORT || "3000");

let token = String(process.env.ARO_GATEWAY_TOKEN || "").trim();
if (token.length < 16) {
  token = crypto.randomBytes(24).toString("hex");
  console.warn(
    "[ARO] ARO_GATEWAY_TOKEN is not set (or shorter than 16 chars). " +
      "Using a random ephemeral token for this session so the gateway boots safely. " +
      "Set ARO_GATEWAY_TOKEN in your environment to sign in from the Web UI.",
  );
}

const gw = startGateway({ host, port, token });

process.on("SIGINT", () => {
  gw.stop();
  process.exit(0);
});
process.on("SIGTERM", () => {
  gw.stop();
  process.exit(0);
});
