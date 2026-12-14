// CP001 §7.8. Only the two disposable SDK sessions created here; no prompts or model calls.
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { pathToFileURL } from "node:url";

const [runtime, main, worker, head] = process.argv.slice(2);
const home = path.resolve("home");
const work = path.join(home, "work", "T001", "a1");
const app = path.resolve("app");
if (process.env.COPILOT_HOME !== app || process.env.TSW_HOME !== home) {
  throw new Error("Expected an isolated probe directory");
}
const { CopilotClient, RuntimeConnection } = await import(
  pathToFileURL(path.join(path.dirname(runtime), "copilot-sdk", "index.js")).href
);
const client = new CopilotClient({
  mode: "coding-agent",
  runtime: RuntimeConnection.forSpawnedStdio({
    path: runtime, args: ["--no-auto-update", "--no-auto-login"], env: process.env,
  }),
});
const sessions = [];
async function open(sessionId, workingDirectory) {
  const session = await client.createSession({
    sessionId, workingDirectory, configDirectory: app, enableConfigDiscovery: true,
    extensions: { enabled: false },
    onPermissionRequest: async ({ kind, serverName, toolName }) => {
      if (kind === "mcp" && serverName === "tsw" &&
          /^(tsw-)?(whoami|present_question|stage_file|ask_user|user_answer)$/.test(toolName)) {
        return { kind: "approve-once" };
      }
      console.error("Unexpected SDK permission request:", kind, serverName, toolName);
      return { kind: "reject" };
    },
  });
  sessions.push(session);
  if (session.sessionId !== sessionId) throw new Error("Unexpected SDK session identity");
}

async function call(sessionId, toolName, args = {}) {
  const rpc = client.connection;
  const deadline = Date.now() + 30000;
  while (true) {
    const { servers } = await rpc.sendRequest("session.mcp.list", { sessionId });
    if (servers.some(s => s.name === "tsw" && s.status === "connected")) break;
    if (Date.now() > deadline) throw new Error("tsw MCP not connected");
    await delay(250);
  }
  const reply = await rpc.sendRequest("session.mcp.callTool", {
    sessionId, serverName: "tsw", toolName, arguments: args,
  });
  if (reply.isError) throw new Error(`tsw ${toolName} failed`);
  return JSON.parse(reply.content[0].text);
}

// Replay hook inputs only. Even on a regression, never execute a PR or answer a peer.
function hook(sessionId, toolName, toolResult) {
  const config = JSON.parse(readFileSync(path.join(app, "hooks", "task-steward.json")));
  const line = config.hooks[toolResult ? "postToolUse" : "preToolUse"][0].powershell;
  const cwd = sessionId === main ? home : work;
  return JSON.parse(execFileSync("powershell", ["-NoProfile", "-NonInteractive", "-Command", line], {
    cwd, timeout: 30000, encoding: "utf8",
    input: JSON.stringify({ sessionId, cwd, toolName, toolCallId: "probe", toolArgs: {}, toolResult }),
  }));
}

function guard(sessionId, toolName, rule) {
  const result = hook(sessionId, toolName);
  return rule ? result.permissionDecision === "deny" && result.permissionDecisionReason.includes(rule)
              : Object.keys(result).length === 0;
}

async function stageFiles() {
  const staged = [];
  for (const [id, area, task, namespace] of [
    [worker, "work", "T001", ""],
    [main, "work", "T001", "work-T001-a1"],
    [main, "runs", "T001", "T001-a1"],
    [main, "runs", "T002", "T002-a1"],
  ]) {
    const dir = path.join(home, area, task, "a1");
    const doc = path.join(dir, "result.md");
    const text = `# ${area}-${task}\n![chart](img/chart.svg)\n`;
    const image = `<svg xmlns="http://www.w3.org/2000/svg"><title>${area}-${task}</title></svg>`;
    mkdirSync(path.join(dir, "img"), { recursive: true });
    writeFileSync(doc, text);
    writeFileSync(path.join(dir, "img", "chart.svg"), image);
    const result = await call(id, "stage_file", { path: doc });
    const link = path.posix.join(namespace, "result.md");
    const local = doc.replaceAll("\\", "/");
    const dest = path.join(app, "session-state", id, "files", namespace);
    if (result.namespace !== namespace || result.relative_link !== link ||
        result.files_path !== path.join(dest, "result.md") ||
        decodeURIComponent(result.markdown) !== `[${link}](${link})（[workdeck](${local})）`) return false;
    staged.push({ dest, text, image });
  }
  // Read only after the last write: an earlier file could have been overwritten.
  return staged.every(({ dest, text, image }) =>
    readFileSync(path.join(dest, "result.md"), "utf8") === text &&
    readFileSync(path.join(dest, "img", "chart.svg"), "utf8") === image);
}

async function identity(id) {
  const who = await call(id, "whoami");
  const roleOK = id === main ? who.role === "orchestrator" :
    who.role === "worker" && who.phase === "live" && who.task_id === "T001" && who.attempt === "a1";
  if (!roleOK || who.session_id !== id || who.runtime.commit !== head ||
      who.runtime.dirty || !who.runtime.started_at) {
    throw new Error(`Wrong identity or build: ${who.role}, ${who.phase}, ${who.runtime?.commit}`);
  }
  return who.runtime.started_at;
}

const checks = {};
try {
  await client.start();
  await open(main, home);
  await open(worker, work);
  const before = await identity(main);
  const peer = await identity(worker);
  const card = await call(main, "present_question", { question: "选择", options: ["甲", "乙"] });
  checks.P1 = card.question === "选择" && JSON.stringify(card.options) === '["甲","乙"]' &&
    guard(main, "answer_session_input", "CC-B13") && guard(worker, "create_pull_request", "CC-B14") &&
    guard(main, "ask_user", "CC-B15") && guard(worker, "ask_user") && guard(main, "tsw-present_question");
  const scenario = JSON.parse(readFileSync(new URL("../scenarios/copilot-e2e.json", import.meta.url)));
  const rule = scenario.drive.find(r => r.id === "answer-T001");
  const { question, options } = rule.after[0].data;
  const asked = await call(worker, "ask_user", { task_id: "T001", question, options });
  const request_id = asked.events[0].data.request_id;
  await client.connection.sendRequest("session.mcp.reload", { sessionId: main });
  const after = await identity(main);
  const continued = await identity(worker);
  checks.P3 = Date.parse(after) > Date.parse(before) && peer === continued;
  checks.startedAt = { main: [before, after], worker: [peer, continued] };
  const { additionalContext } = hook(worker, "ask_user", {
    resultType: "success", textResultForLlm: `User responded: ${rule.text}`,
  });
  const message_id = additionalContext?.match(/\bM-T001-\d+/)?.[0];
  if (!message_id || !additionalContext.includes(request_id)) throw new Error("No bound form answer");
  await call(worker, "user_answer", { task_id: "T001", request_id, message_id, answer: rule.text });
  checks.P2 = await stageFiles();
} finally {
  try {
    const cleanup = await Promise.allSettled(sessions.map(async session => {
      await session.disconnect();
      await client.deleteSession(session.sessionId);
    }));
    const failed = cleanup.find(r => r.status === "rejected");
    if (failed) throw failed.reason;
    const left = await client.listSessions();
    if (left.some(s => [main, worker].includes(s.sessionId))) throw new Error("Probe not cleaned up");
    writeFileSync("cleaned.json", JSON.stringify({ main, worker }));
  } finally {
    await client.stop();
  }
}
writeFileSync("checks.json", JSON.stringify(checks));
