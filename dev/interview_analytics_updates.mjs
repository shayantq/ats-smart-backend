// اجرای محلی از طریق test_analytics_updates_live.py با سه نشست مجزا
import { createRequire } from "node:module";
import { createInterface } from "node:readline";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = fileURLToPath(new URL("../frontend/", import.meta.url)).replace(/[\\/]$/, "");
const require = createRequire(new URL("../frontend/package.json", import.meta.url));
const { chromium } = require("playwright");
const { createServer } = await import(pathToFileURL(root + "/node_modules/vite/dist/node/index.js"));
const target = "http://127.0.0.1:" + Number(process.argv[2]);
const entry = `
import React from "react";
import {createRoot} from "react-dom/client";
import {QueryClient,QueryClientProvider} from "@tanstack/react-query";
import Panel from "/src/components/interview/InterviewAnalyticsPanel.tsx";
const {viewer,id,assigned}=window.fixture;
createRoot(document.getElementById("root")).render(
  <QueryClientProvider client={new QueryClient()}>
    <Panel interviewId={id} interviewerId={assigned} viewer={viewer}/>
  </QueryClientProvider>
);`;
const server = await createServer({
  root, configFile: false, logLevel: "silent",
  define: { "import.meta.env.VITE_API_BASE_URL": JSON.stringify("/api/v1") },
  server: { host: "127.0.0.1", port: 0, hmr: false, proxy: { "/api": { target, ws: true } } },
  plugins: [{
    name: "analytics-test",
    configureServer(s) {
      s.middlewares.use((req, res, next) => {
        if (req.url !== "/test") return next();
        res.setHeader("Content-Type", "text/html");
        res.end('<!doctype html><html dir="rtl" lang="fa"><meta charset="utf-8"><div id="root"></div><script type="module" src="/updates.tsx"></script></html>');
      });
    },
    resolveId(id) { if (id === "/updates.tsx") return root + "/updates.tsx"; },
    load(id) { if (id.endsWith("/updates.tsx")) return entry; },
  }],
  esbuild: { jsx: "automatic" },
});
await server.listen();
const origin = "http://127.0.0.1:" + server.httpServer.address().port;
console.log(origin);
const lines = createInterface({ input: process.stdin });
const { people, id, failure } = JSON.parse((await lines[Symbol.asyncIterator]().next()).value);
lines.close();
const browser = await chromium.launch({ channel: "chrome" });
const stats = { loads: [0,0,0], requests: [0,0,0], connections: [0,0,0] };
try {
  const pages = await Promise.all(people.map(async ({token, ...viewer}, i) => {
    const page = await browser.newPage();
    page.setDefaultTimeout(18000);
    page.on("load", () => stats.loads[i]++);
    page.on("request", r => { if (r.url().endsWith("/analytics/")) stats.requests[i]++; });
    page.on("pageerror", e => console.error(e.name));
    await page.addInitScript(({token, viewer, id, assigned}) => {
      localStorage.setItem("ats_smart_access_token", token);
      window.fixture = {viewer, id, assigned};
      window.connections = [];
      window.notices = [];
      window.WebSocket = class extends WebSocket {
        constructor(...args) {
          super(...args);
          if (this.url.endsWith("/notifications/interview-analytics")) {
            window.connections.push(this);
            this.addEventListener("message", e => {
              const event = JSON.parse(e.data);
              if (event.event_type === "INTERVIEW_ANALYTICS_CONNECTED") this.accepted = true;
              else window.notices.push(event.status ?? event.event_type);
            });
          }
        }
      };
    }, {token, viewer, id, assigned: people[2].id});
    await page.goto(origin + "/test");
    await page.getByText(/در صف پردازش/).waitFor();
    if (i !== 2) await page.waitForFunction(() => window.connections[0]?.accepted);
    return page;
  }));
  console.log("pending");
  await Promise.all(pages.map(page => page.getByText(/در حال انجام/).waitFor()));
  await pages[1].evaluate(() => window.connections[0].close());
  console.log("processing");
  await Promise.all(pages.map(page => (failure ? page.getByText(/تحلیل مصاحبه ناموفق/) :
    page.getByRole("note", { name: "راهنمای تصمیم‌گیری" })).waitFor()));
  await pages[1].waitForFunction(() => window.connections[1]?.accepted);
  stats.connections = await Promise.all(pages.map(page => page.evaluate(() => window.connections.length)));
  stats.notices = await Promise.all(pages.map(page => page.evaluate(() => window.notices)));
  console.log(JSON.stringify(stats));
} finally {
  await browser.close();
  await server.close();
}
