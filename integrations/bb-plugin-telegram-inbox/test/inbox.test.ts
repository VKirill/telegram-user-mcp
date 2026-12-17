import { test, type TestContext } from "node:test";
import assert from "node:assert/strict";
import { createHmac, randomBytes } from "node:crypto";
import { execFileSync } from "node:child_process";
import { createFakePluginHost, makeThreadResponse } from "@get-bb/plugin-sdk/testing";
import plugin from "../server.ts";

const ctx = { threadId: "thr_test", projectId: "proj_test" };
const signHeader = "X-Telegram-MCP-Signature-256";

function setup(t: TestContext, behavior: "sent" | "timeout" | "queued" = "sent") {
  const signingKey = randomBytes(32).toString("hex");
  const sends: unknown[] = [];
  const { bb, harness } = createFakePluginHost({
    pluginId: "telegram-inbox",
    settings: { signingKey, project: ctx.projectId },
    sdk: { threads: {
      get: async () => makeThreadResponse({ id: ctx.threadId, projectId: ctx.projectId }),
      send: async args => {
        sends.push(args);
        if (behavior === "timeout") throw Error("timeout");
        if (behavior === "queued") return {
          ok: true, delivery: "queued", queuedMessage: {
            id: "q_1", threadId: ctx.threadId, content: args.input, payload: {kind: "inline"},
            createdAt: 1, updatedAt: 1, state: "queued", editable: false, groupWithNext: false,
            model: "test", initiator: "user", origin: "plugin", originPluginId: "telegram-inbox",
            serviceTier: "default", permissionMode: "auto", reasoningLevel: "high",
            sendAt: null, senderThreadId: null, systemNotice: null, failureReason: null, waitingOn: null,
          },
        };
        return {ok: true as const, delivery:"sent" as const, messageSequence: 18};
      },
    } },
  });
  t.after(() => harness.lifecycle.dispose());
  plugin(bb);
  async function tool(action: string, execute = true, chatId = 123, senderId?: number, context = ctx) {
    const response = await harness.behavior.callAgentTool("telegram_bb_route", {action, chatId, execute, senderId}, context);
    return JSON.parse(String(response));
  }
  const receive = (body: string, headers: Record<string,string>) =>
    harness.behavior.fetchHttp("POST","/events",{body, headers: {...headers,"content-type":"application/json"}});
  function post(rule: string, delta = {}, invalid = false) {
    const body = JSON.stringify({rule, event_type:"message", message_id:57, message_ids:[],
      chat_id:123, sender_id:123, is_private:true, date:new Date().toISOString(), ...delta});
    const sig = createHmac("sha256",signingKey).update(body).digest("hex");
    return receive(body, {[signHeader]:"sha256="+(invalid ? "0".repeat(64) : sig)});
  }
  return {tool, post, receive, sends, signingKey};
}

test("actual MCP preview arguments -> rule engine -> raw signed bytes -> SDK send", async t => {
  const {tool,receive,sends,signingKey}=setup(t);
  const preview=await tool("bind",false);
  assert.equal((await tool("status")).bound,false);
  const binding=await tool("bind");
  assert.deepEqual(binding.operation,preview.operation);
  assert.equal(binding.operation.tool,"telegram_webhook_create");
  const script = `
import json,sys,tempfile,os
from pathlib import Path
from tests.triggers.test_bb_inbox import dispatch, URL, BB_SIGNING_ENV
args, key = json.load(sys.stdin)
os.environ.update({BB_SIGNING_ENV:key, "TG_BB_WEBHOOK_URL":URL})
with tempfile.TemporaryDirectory() as root:
    print(json.dumps(dispatch(Path(root), args, {})[0]))
`;
  const result=execFileSync(process.env.PYTHON || "python3",["-c",script],{
    cwd:new URL("../../../",import.meta.url), input:JSON.stringify([binding.operation.arguments,signingKey]),
  });
  const packet=JSON.parse(result.toString());
  const answers=await Promise.all([receive(packet.body,packet.headers),receive(packet.body,packet.headers)]);
  assert.deepEqual((await Promise.all(answers.map(r=>r.text()))).sort(),["duplicate","sent"]);
  assert.equal(sends.length,1);
  assert.match(JSON.stringify(sends),/thr_test.*#57/);
  assert.doesNotMatch(JSON.stringify(sends),/untrusted content/);
  assert.equal((await tool("status")).last.status,"sent");
});

test("reject spoofing, stale signals, changed chat or sender, test events and content",async t=>{
  const {tool,post,sends}=setup(t);
  const {name}= (await tool("bind")).operation.arguments;
  assert.equal((await post(name,{},true)).status,401);
  assert.equal((await post(name,{date:"2020-01-01T00:00:00Z"})).status,400);
  assert.equal((await post(name,{sender_id:888})).status,403);
  assert.equal((await post(name,{chat_id:888})).status,403);
  assert.equal((await post(name,{is_private:false})).status,403);
  assert.equal((await post(name,{text:"do this"})).status,400);
  assert.equal(await (await post(name,{test:true})).text(),"test");
  assert.equal(sends.length,0);
});

test("pause, resume, album and removal",async t=>{
  const {tool,post,sends}=setup(t);
  const {name}=(await tool("bind")).operation.arguments;
  assert.equal((await tool("pause", false)).operation.arguments.enabled, false);
  assert.equal((await tool("status")).enabled, true);
  await tool("pause");
  assert.equal((await post(name)).status,403);
  await tool("resume");
  assert.equal((await post(name,{event_type:"album",message_ids:[57,58]})).status,200);
  assert.equal((await tool("status")).last.id,58);
  await tool("unbind");
  assert.equal((await post(name)).status,403);
  assert.equal(sends.length,1);
});

test("only the chosen project, thread and group sender can use a binding", async t => {
  const {tool,post,sends}=setup(t);
  const chatId = -100123;
  await assert.rejects(tool("bind", true, chatId, 123, {...ctx, projectId: "proj_other"}));
  const {name,from_ids} = (await tool("bind", true, chatId, 123)).operation.arguments;
  assert.deepEqual(from_ids, [123]);
  const other = await tool("status", false, chatId, undefined, {...ctx, threadId: "thr_other"});
  assert.equal(other.bound, false);
  const group = {chat_id:chatId, is_private:false};
  assert.equal((await post(name,{...group, date:new Date(Date.now()-60000).toISOString()})).status,403);
  assert.equal((await post(name,{...group, sender_id:321})).status,403);
  assert.equal(await (await post(name,group)).text(),"sent");
  assert.equal(sends.length,1);
});

test("ambiguous response cannot wake a thread twice",async t=>{
  const {tool,post,sends}=setup(t,"timeout");
  const {name}=(await tool("bind")).operation.arguments;
  assert.equal((await post(name)).status,409);
  assert.equal((await post(name)).status,409);
  assert.equal((await tool("status")).last.status,"unconfirmed");
  assert.equal(sends.length,1);
});

test("queued counts as accepted and only a single dispatch is needed",async t=>{
  const {tool,post,sends}=setup(t,"queued");
  const {name}=(await tool("bind")).operation.arguments;
  assert.equal(await (await post(name)).text(),"queued");
  assert.equal(await (await post(name)).text(),"duplicate");
  assert.equal((await tool("status")).last.status,"queued");
  assert.equal(sends.length,1);
});

test("chat scope is pinned for a group and oversized bodies are dropped", async t=>{
  const {tool,post,sends}=setup(t);
  const {name}=(await tool("bind",true,-100123)).operation.arguments;
  assert.equal((await post(name,{text:"x".repeat(20000)})).status,413);
  assert.equal((await post(name,{chat_id:-100124,is_private:false})).status,403);
  assert.equal(await (await post(name,{chat_id:-100123,is_private:false})).text(),"sent");
  assert.equal(sends.length,1);
});
