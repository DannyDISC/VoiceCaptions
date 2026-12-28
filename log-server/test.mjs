// node --test log-server/test.mjs
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mock, test } from "node:test";
import { LIMITS, makeEnv, ring, worker } from "./local.mjs";

const hash = (text) => createHash("sha256").update(text).digest("hex");
const PASSWORD = "a password only for this test", BASE = "https://app.dannydeaf.com/voicecaption/v1/logs";
const id = (n) => n.toString(16).padStart(32, "0");
const box = (size = 500, fill = 7) => { const bytes = new Uint8Array(size).fill(fill); bytes.set([0x56, 0x43, 0x4c, 0x31]); return bytes; };

function server(check = hash(PASSWORD)) {
  const env = makeEnv(check);
  const ask = async (method, path, { body, code = "mine", password, ip = "192.0.2.1", headers = {} } = {}) => {
    const all = { "CF-Connecting-IP": ip, "X-Log-Check": hash(code), "X-Log-Code": code, ...headers };
    if (body) all["Content-Length"] ??= String(body.length);
    if (password) all.Authorization = `Bearer ${password}`;
    return worker.fetch(new Request(BASE + path, { method, body, headers: all }), env);
  };
  return { env, ask, put: async (n, part = 0, more = {}) => (await ask("PUT", `/${id(n)}/${part}`, { body: box(), ...more })).status };
}

test("a log is kept, read and deleted", async () => {
  const { ask, put } = server();
  assert.equal(await put(1, 0), 201);
  assert.equal(await put(1, 1, { body: box(600, 9) }), 201);
  assert.equal(await put(1, 1, { body: box(700, 8) }), 201);  // the same number again takes its place
  const list = await (await ask("GET", "", { password: PASSWORD })).json();
  assert.deepEqual(list.map((one) => one.id), [id(1)]);
  const all = new DataView(await (await ask("GET", `/${id(1)}`, { password: PASSWORD })).arrayBuffer());
  assert.deepEqual([all.byteLength, all.getUint16(0), all.getUint32(2), all.getUint16(506), all.getUint32(508)], [1212, 0, 500, 1, 700]);
  assert.equal((await ask("DELETE", `/${id(1)}`, { code: "other" })).status, 403);
  assert.equal((await ask("DELETE", `/${id(1)}`)).status, 200);
  assert.equal((await ask("DELETE", `/${id(1)}`)).status, 404);
  assert.equal((await ask("GET", `/${id(1)}`, { password: PASSWORD })).status, 404);
  assert.deepEqual(await (await ask("GET", "", { password: PASSWORD })).json(), []);
  await put(2);  // the owner can delete too, for example a flood of a stranger
  assert.equal((await ask("DELETE", `/${id(2)}`, { password: "wrong" })).status, 401);
  assert.equal((await ask("DELETE", `/${id(2)}`, { password: PASSWORD, code: "other" })).status, 200);
  assert.equal((await ask("GET", `/${id(2)}`, { password: PASSWORD })).status, 404);
});

test("nobody reads without the password", async () => {
  const { ask, put } = server();
  await put(1);
  for (const path of ["", `/${id(1)}`, `/${id(2)}`])
    for (const password of [undefined, "wrong", hash(PASSWORD)]) assert.equal((await ask("GET", path, { password })).status, 401);
  for (const check of [undefined, "", "short"]) {  // the secret was forgotten
    const other = server(check);
    for (const password of [undefined, "", "undefined"]) assert.equal((await other.ask("GET", "", { password })).status, 401);
  }
});

test("only good packages, and only from the same program", async () => {
  const { ask, put } = server();
  assert.equal(await put(1, 0, { body: new Uint8Array(500) }), 400);
  assert.equal(await put(1, 0, { body: box(416) }), 400);
  assert.equal(await put(1, 0, { body: box(LIMITS.package + 1) }), 413);
  assert.equal(await put(1, 0, { body: box(LIMITS.package + 1), headers: { "Content-Length": "9" } }), 413);
  assert.equal(await put(1, 0, { headers: { "Content-Length": "x" } }), 411);
  assert.equal(await put(1, 0, { headers: { "X-Log-Check": "x" } }), 400);
  assert.equal(await put(1, 0), 201);
  assert.equal(await put(1, 1, { code: "other" }), 403);
  for (const [method, path] of [["PUT", `/${id(1)}/1000`], ["PUT", `/${id(1)}/01`], ["PUT", "/xyz/0"], ["GET", "/../.."], ["GET", "/"], ["GET", `/${id(1)}/`]])
    assert.equal((await ask(method, path, { body: method === "PUT" ? box() : undefined, password: PASSWORD })).status, 404);
  for (const [method, path] of [["POST", ""], ["PUT", ""], ["DELETE", ""], ["GET", `/${id(1)}/0`], ["OPTIONS", `/${id(1)}`]])
    assert.equal((await ask(method, path, { password: PASSWORD })).status, 405);
});

test("one log cannot grow without end", async () => {
  const { put } = server();
  let part = 0;
  while (await put(1, part, { body: box(LIMITS.package) }) === 201) part++;
  assert.equal(part, Math.floor(LIMITS.log / LIMITS.package));
  assert.equal(await put(1, 0, { body: box(LIMITS.package) }), 201);  // a repeated one is not counted twice
  assert.equal(await put(1, 0, { body: box() }), 201);
  assert.equal(await put(1, part, { body: box(LIMITS.package) }), 201);
});

test("30 days after the first package, everything is gone", async () => {
  mock.timers.enable({ apis: ["Date"], now: 1_800_000_000_000 });
  try {
    const { env, ask, put } = server();
    await put(1);
    mock.timers.tick(20 * 24 * 3600_000);
    await put(1, 1);  // it does not make the time longer
    await put(2);
    mock.timers.tick(10 * 24 * 3600_000 - 1);
    await ring(env);
    assert.equal((await ask("GET", `/${id(1)}`, { password: PASSWORD })).status, 200);
    mock.timers.tick(1);
    assert.equal(await put(1, 2), 410);
    await ring(env);
    assert.equal((await ask("GET", `/${id(1)}`, { password: PASSWORD })).status, 404);
    assert.deepEqual((await (await ask("GET", "", { password: PASSWORD })).json()).map((one) => one.id), [id(2)]);
    mock.timers.tick(20 * 24 * 3600_000);
    await ring(env);
    await ring(env);
    assert.deepEqual(await (await ask("GET", "", { password: PASSWORD })).json(), []);
    for (const { all } of [env.LOGS, env.LIST])
      for (const { ctx } of all.values()) assert.deepEqual([...ctx.storage.data.keys()].filter((name) => name !== "count"), []);
    assert.equal((await env.LIST.get({ name: "list" }).ctx.storage.get("count")).live, 0);
  } finally { mock.timers.reset(); }
});

test("many packages at once count as one log", async () => {
  const { env, ask, put } = server();
  const answers = await Promise.all(Array.from({ length: 12 }, (_, part) => put(1, part)));
  assert.deepEqual(new Set(answers), new Set([201]));
  assert.equal((await env.LIST.get({ name: "list" }).ctx.storage.get("count")).live, 1);
  await Promise.all(Array.from({ length: 12 }, (_, n) => put(n + 2)));
  assert.equal((await env.LIST.get({ name: "list" }).ctx.storage.get("count")).live, 13);
  assert.equal((await (await ask("GET", "", { password: PASSWORD })).json()).length, 13);
});

test("a lost alarm does not keep anything", async () => {
  mock.timers.enable({ apis: ["Date"], now: 1_800_000_000_000 });
  try {
    const { env, ask, put } = server();
    await put(1);
    for (const { all } of [env.LOGS, env.LIST]) for (const { ctx } of all.values()) await ctx.storage.deleteAlarm();
    mock.timers.tick(LIMITS.keep);
    assert.equal((await ask("GET", `/${id(1)}`, { password: PASSWORD })).status, 404);
    assert.equal(env.LOGS.get({ name: id(1) }).ctx.storage.data.size, 0);
    const list = env.LIST.get({ name: "list" }).ctx.storage;
    await list.put("count", { ...await list.get("count"), live: LIMITS.live });
    assert.equal(await put(2), 507);  // but it starts the alarm again
    mock.timers.tick(3600_000);
    await ring(env);
    assert.equal(await put(2), 201);
  } finally { mock.timers.reset(); }
});

test("strangers cannot fill it", async () => {
  mock.timers.enable({ apis: ["Date"], now: 1_800_000_000_000 });
  try {
    const { env, put } = server();
    for (let n = 0; n < LIMITS.sender; n++) {
      assert.equal(await put(n, 0, { ip: `2001:db8::${n}:1` }), 201);
      env.LIST.get({ name: "list" }).sleep();
    }
    const list = env.LIST.get({ name: "list" }).ctx.storage, day = 24 * 3600_000;
    assert.equal(JSON.stringify([...list.data]).includes("2001"), false);  // no address is saved
    assert.equal(await put(99, 0, { ip: "2001:0db8:0:2:ffff::1" }), 429);
    assert.equal(await put(0, 1, { ip: "2001:db8::1" }), 201);  // a log that is there goes on
    assert.equal(await put(99, 0, { ip: "2001:db8:1::1" }), 201);
    mock.timers.tick(day);
    assert.equal(await put(100, 0, { ip: "2001:db8::1" }), 201);
    assert.equal([...list.data.keys()].filter((name) => name.startsWith("from:")).length, 1);  // the old ones are gone
    const count = await list.get("count");
    await list.put("count", { ...count, news: LIMITS.day });
    assert.equal(await put(101), 429);
    mock.timers.tick(day);
    assert.equal(await put(101), 201);
    await list.put("count", { ...count, live: LIMITS.live });
    assert.equal(await put(102), 507);
    await ring(env);  // a wrong number repairs itself
    assert.equal(await put(102), 201);
  } finally { mock.timers.reset(); }
});
