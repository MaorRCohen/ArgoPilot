// Fails when a page shows a service as down while the services are up. Builds the app with NO backend reachable,
// then serves it with healthy backends and reads the pages the way a grower's browser gets them. A page frozen
// at build time shows the state of the build, not the state of the services.
import { spawn, spawnSync } from "node:child_process";
import { createServer as createHttpServer } from "node:http";
import { createServer as createNetServer } from "node:net";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const nextBin = join(root, "node_modules", "next", "dist", "bin", "next");
const SERVICES = ["registry", "weather", "planner"];
const PAGES = ["/", "/plots/00000000-0000-4000-8000-000000000001"];

// A port nothing listens on: the port is taken and released again.
function freePort() {
  return new Promise((resolve, reject) => {
    const probe = createNetServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

// A healthy stand-in for a backend: answers /health and the list endpoints, counts every request.
function startBackend(name, port, counts) {
  const server = createHttpServer((req, res) => {
    counts[name] += 1;
    const known = req.url === "/health" || req.url.startsWith("/v1/");
    res.writeHead(known ? 200 : 404, { "content-type": "application/json" });
    res.end(JSON.stringify(known ? (req.url === "/health" ? { status: "ok" } : []) : { code: "NOT_FOUND" }));
  });
  return new Promise((resolve) => server.listen(port, "127.0.0.1", () => resolve(server)));
}

function fail(message, details = "") {
  console.error(`check-live-status: ${message}`);
  if (details) console.error(details);
  process.exitCode = 1;
}

async function main() {
  // 1. Build as the deploy does: no backend URL is set, so no backend is reachable. An empty value counts as not set
  // (and overrides any .env.local). A URL that is set but closed does not freeze the page; an unset one does.
  const build = spawnSync(process.execPath, [nextBin, "build"], {
    cwd: root,
    env: { ...process.env, REGISTRY_URL: "", WEATHER_URL: "", PLANNER_URL: "", NEXT_TELEMETRY_DISABLED: "1" },
    stdio: "inherit",
  });
  if (build.status !== 0) return fail("next build failed");

  // 2. Start healthy backends, then the built app on a free port.
  const counts = { registry: 0, weather: 0, planner: 0 };
  const ports = { registry: await freePort(), weather: await freePort(), planner: await freePort() };
  const backends = await Promise.all(SERVICES.map((name) => startBackend(name, ports[name], counts)));
  const appPort = await freePort();
  const appUrl = `http://127.0.0.1:${appPort}`;
  const logs = [];
  const app = spawn(process.execPath, [nextBin, "start", "-H", "127.0.0.1", "-p", String(appPort)], {
    cwd: root,
    env: {
      ...process.env,
      REGISTRY_URL: `http://127.0.0.1:${ports.registry}`,
      WEATHER_URL: `http://127.0.0.1:${ports.weather}`,
      PLANNER_URL: `http://127.0.0.1:${ports.planner}`,
      NEXT_TELEMETRY_DISABLED: "1",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  app.stdout.on("data", (chunk) => logs.push(chunk));
  app.stderr.on("data", (chunk) => logs.push(chunk));

  try {
    // 3. Read the pages and look for a service reported down.
    await waitForApp(appUrl);
    const problems = [];
    for (const page of PAGES) {
      const before = { ...counts };
      const response = await fetch(appUrl + page, { signal: AbortSignal.timeout(60_000) });
      // React splits the words with comments ("registry<!-- --> <!-- -->down"); remove them to read the text.
      const text = (await response.text()).replaceAll("<!-- -->", "");
      const reqs = SERVICES.map((name) => `${name} ${counts[name] - before[name]}`).join(", ");
      console.log(`${page}: HTTP ${response.status}, backend requests: ${reqs}`);

      const downs = text.match(/(registry|weather|planner) down/g) ?? [];
      if (downs.length > 0) problems.push(`${page} shows ${[...new Set(downs)].join(", ")}`);
      const notUp = SERVICES.filter((name) => !text.includes(`${name} up`));
      if (notUp.length > 0) problems.push(`${page} does not show ${notUp.map((n) => `${n} up`).join(", ")}`);
    }
    if (problems.length > 0) {
      fail("a page reports a service down while every backend is up:", problems.map((p) => `  ${p}`).join("\n"));
    } else {
      console.log("check-live-status: every page reports every service up");
    }
  } catch (error) {
    fail(`could not read the app: ${error.message}`, logs.join("").slice(-2000));
  } finally {
    app.kill();
    for (const server of backends) server.close();
  }
}

async function waitForApp(url) {
  const start = Date.now();
  for (;;) {
    try {
      await fetch(url + "/", { signal: AbortSignal.timeout(5000) });
      return;
    } catch {
      if (Date.now() - start > 60_000) throw new Error("next start did not answer within 60 s");
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
  }
}

await main();
