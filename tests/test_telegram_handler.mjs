import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";

import { TelegramBridge } from "../gateway/src/telegram.ts";

const OWNER = "9170561451";

/** Minimal stand-in for api.telegram.org that records every Bot API call. */
function fakeTelegramApi() {
  const calls = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (chunk) => (body += chunk));
    req.on("end", () => {
      let parsed = {};
      try {
        parsed = JSON.parse(body || "{}");
      } catch {
        parsed = { raw: body };
      }
      calls.push({ method: String(req.url || "").split("/").pop(), body: parsed });
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true, result: { message_id: calls.length } }));
    });
  });
  return { server, calls };
}

async function withBridge(run) {
  const api = fakeTelegramApi();
  await new Promise((resolve) => api.server.listen(0, "127.0.0.1", resolve));
  const { port } = api.server.address();
  const state = { goals: [], commands: [], approvals: [] };
  const bridge = new TelegramBridge(
    "test-token",
    OWNER,
    {
      onGoal: async (goal) => {
        state.goals.push(goal);
        // Mirrors gateway/src/index.ts: runTask() then send "[STATUS] summary".
        await bridge.sendMessage("[DONE] ARO OK");
      },
      onCommand: async (cmd) => {
        state.commands.push(cmd);
        return "Commands: /status, /upgrade, /rollback";
      },
      onApproval: async (requestId, approved) => {
        state.approvals.push({ requestId, approved });
      },
    },
    `http://127.0.0.1:${port}`,
  );
  try {
    await run({ bridge, api, state });
  } finally {
    bridge.stop();
    await new Promise((resolve) => api.server.close(resolve));
  }
}

test("owner message reaches the goal handler and a non-empty reply is sent back", async () => {
  await withBridge(async ({ bridge, api, state }) => {
    await bridge.handleUpdate({ update_id: 1, message: { chat: { id: Number(OWNER) }, text: "Hii" } });

    assert.deepEqual(state.goals, ["Hii"], "goal handler must receive the exact owner text");
    const sent = api.calls.filter((c) => c.method === "sendMessage");
    assert.equal(sent.length, 1, "exactly one reply must be sent");
    assert.equal(String(sent[0].body.chat_id), OWNER);
    const text = String(sent[0].body.text || "");
    assert.ok(text.length > 8, `reply text must not be empty, got: ${JSON.stringify(text)}`);
    assert.ok(!/error|failed|traceback/i.test(text), `reply must not be an error: ${text}`);
  });
});

test("messages from any other chat are ignored", async () => {
  await withBridge(async ({ bridge, api, state }) => {
    await bridge.handleUpdate({ update_id: 2, message: { chat: { id: 12345 }, text: "delete everything" } });
    assert.deepEqual(state.goals, []);
    assert.equal(api.calls.length, 0);
  });
});

test("slash commands go to the command handler and get an answer", async () => {
  await withBridge(async ({ bridge, api, state }) => {
    await bridge.handleUpdate({ update_id: 3, message: { chat: { id: Number(OWNER) }, text: "/status" } });
    assert.deepEqual(state.commands, ["/status"]);
    assert.deepEqual(state.goals, []);
    assert.equal(api.calls.length, 1);
    assert.match(String(api.calls[0].body.text), /Commands:/);
  });
});

test("empty text and missing text are dropped", async () => {
  await withBridge(async ({ bridge, api, state }) => {
    await bridge.handleUpdate({ update_id: 4, message: { chat: { id: Number(OWNER) }, text: "   " } });
    await bridge.handleUpdate({ update_id: 5, message: { chat: { id: Number(OWNER) } } });
    assert.deepEqual(state.goals, []);
    assert.deepEqual(state.commands, []);
    assert.equal(api.calls.length, 0);
  });
});

test("approval callbacks from the owner reach the approval handler", async () => {
  await withBridge(async ({ bridge, api, state }) => {
    await bridge.handleUpdate({
      update_id: 6,
      callback_query: { id: "cb-1", message: { chat: { id: Number(OWNER) } }, data: "apr:1:req-42" },
    });
    assert.deepEqual(state.approvals, [{ requestId: "req-42", approved: true }]);
    assert.equal(api.calls.filter((c) => c.method === "answerCallbackQuery").length, 1);
  });
});
