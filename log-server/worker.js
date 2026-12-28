// The server for the problem logs of Voice Captions: one Cloudflare Worker with Durable Objects.
//
// It keeps locked texts for 30 days. It cannot read them: only the developer has the private key (see
// voicecaptions/locked.py). It never saves the internet address of a sender, only a scrambled number of it for about one day,
// and Cloudflare's own request logs must stay off (see cloudflare.config.ts). After something is deleted, Cloudflare can keep a
// backup of it for up to 30 more days, also of the scrambled numbers. Nobody can turn that off.
//
//   PUT    /voicecaption/v1/logs/<id>/<number>   one locked package   X-Log-Check: SHA-256 of the delete code
//   DELETE /voicecaption/v1/logs/<id>            X-Log-Code: the delete code, or Authorization
//   GET    /voicecaption/v1/logs                 the list             Authorization: Bearer <read password>
//   GET    /voicecaption/v1/logs/<id>            all packages         Authorization: Bearer <read password>
//
// Needed: the secret READ_CHECK, the SHA-256 of the read password. Without it, nobody can read.

import { DurableObject } from "cloudflare:workers";

const HOUR = 3600_000;
export const LIMITS = {
  keep: 30 * 24 * HOUR,
  package: 64 * 1024,  // bytes
  log: 500_000,        // bytes of one start of the program. The app needs less, also with 1000 small packages
  live: 10_000,        // logs at the same time, about 330 new ones a day: at most 5 GB, as much as Cloudflare includes
  day: 2000,           // new logs in a day
  sender: 40,          // new logs from one internet address in a day
};
const PATH = /^\/voicecaption\/v1\/logs(?:\/([0-9a-f]{32})(?:\/(0|[1-9]\d{0,2}))?)?$/;
const MARK = [0x56, 0x43, 0x4c, 0x31];  // "VCL1"
const HEAD = 416;                       // bytes before the text

const say = (status, body = null, more = {}) => new Response(body, {
  status, headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", ...more },
});

async function sha256(text) {
  const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** Takes the same time for every wrong answer. Both are SHA-256 texts. */
function same(one, two) {
  if (typeof one !== "string" || typeof two !== "string" || one.length !== 64 || two.length !== 64) return false;
  let different = 0;
  for (let i = 0; i < 64; i++) different |= one.charCodeAt(i) ^ two.charCodeAt(i);
  return different === 0;
}

const reader = async (request, env) =>
  same(await sha256((request.headers.get("Authorization") ?? "").replace(/^Bearer /, "")), env.READ_CHECK?.toLowerCase());

/** One home can have very many IPv6 addresses. They begin with the same three parts. */
function sender(address) {
  if (!address.includes(":")) return address;
  const [front, back] = address.split("::");
  const parts = front ? front.split(":") : [];
  if (back !== undefined) while (parts.length < 3) parts.push("0");
  return parts.slice(0, 3).map((part) => part.replace(/^0+(?=.)/, "").toLowerCase()).join(":");
}

export default {
  async fetch(request, env) {
    const [found, id, number] = PATH.exec(new URL(request.url).pathname) ?? [];
    if (!found) return say(404);
    const log = id && env.LOGS.get(env.LOGS.idFromName(id));

    if (request.method === "PUT" && number) {
      const check = request.headers.get("X-Log-Check") ?? "";
      const size = Number(request.headers.get("Content-Length") ?? NaN);
      if (!/^[0-9a-f]{64}$/.test(check)) return say(400);
      if (!Number.isInteger(size)) return say(411);
      if (size > LIMITS.package) return say(413);
      const bytes = new Uint8Array(await request.arrayBuffer());
      if (bytes.length > LIMITS.package) return say(413);
      if (bytes.length <= HEAD || MARK.some((byte, i) => bytes[i] !== byte)) return say(400);
      return say(await log.add(id, Number(number), bytes, check, sender(request.headers.get("CF-Connecting-IP") ?? "")));
    }
    if (request.method === "DELETE" && id && !number) {
      const owner = request.headers.has("Authorization");
      if (owner && !await reader(request, env)) return say(401);
      return say(await log.remove(id, owner ? null : await sha256(request.headers.get("X-Log-Code") ?? "")));
    }
    if (request.method === "GET" && !number) {
      if (!await reader(request, env)) return say(401);
      if (!id) {
        const after = new URL(request.url).searchParams.get("after") ?? "";
        const list = await env.LIST.get(env.LIST.idFromName("list")).list(after);
        return say(200, JSON.stringify(list), { "Content-Type": "application/json" });
      }
      const all = await log.read();
      return all ? say(200, all, { "Content-Type": "application/octet-stream" }) : say(404);
    }
    return say(405);
  },
};

/** The log of one start of the program. It deletes itself 30 days after the first package. */
export class Log extends DurableObject {
  /** The first package makes the log. The others wait, so that it is counted only once. */
  open = (id, check, from) => this.ctx.blockConcurrencyWhile(async () => {
    const store = this.ctx.storage;
    if (await store.get("about")) return 201;
    const first = Date.now();
    const answer = await this.env.LIST.get(this.env.LIST.idFromName("list")).admit(id, first, from);
    if (answer === 201) {
      await store.setAlarm(first + LIMITS.keep);
      await store.put("about", { first, check, size: 0 });
    }
    return answer;
  });

  /** Too old: only when Cloudflare did not call alarm(). */
  async old(about) {
    if (Date.now() < about.first + LIMITS.keep) return false;
    await this.clear();
    return true;
  }

  async add(id, number, bytes, check, from) {
    const store = this.ctx.storage;
    if (!await store.get("about")) {
      const answer = await this.open(id, check, from);
      if (answer !== 201) return answer;
    }
    const about = await store.get("about");
    if (!about || await this.old(about)) return 410;
    if (!same(about.check, check)) return 403;
    // The same number again: the answer did not reach the app, and the text can be longer now.
    const name = `part:${String(number).padStart(3, "0")}`;
    const size = about.size + bytes.length - ((await store.get(name))?.length ?? 0);
    if (size > LIMITS.log) return 413;
    await store.put({ about: { ...about, size }, [name]: bytes });
    return 201;
  }

  /** check: null for the owner of the read password. */
  async remove(id, check) {
    const about = await this.ctx.storage.get("about");
    if (!about) return 404;
    if (check !== null && !same(about.check, check)) return 403;
    await this.clear();
    await this.env.LIST.get(this.env.LIST.idFromName("list")).forget(id, about.first);
    return 200;
  }

  /** Each package: its number (2 bytes), its size (4 bytes) and its bytes. null when there is no log. */
  async read() {
    const about = await this.ctx.storage.get("about");
    if (!about || await this.old(about)) return null;
    const parts = await this.ctx.storage.list({ prefix: "part:" });
    if (!parts.size) return null;
    const all = new Uint8Array([...parts.values()].reduce((sum, part) => sum + part.length + 6, 0));
    const view = new DataView(all.buffer);
    let at = 0;
    for (const [name, part] of parts) {
      view.setUint16(at, Number(name.slice(5)));
      view.setUint32(at + 2, part.length);
      all.set(part, at + 6);
      at += 6 + part.length;
    }
    return all;
  }

  async clear() {
    await this.ctx.storage.deleteAll();
    await this.ctx.storage.deleteAlarm();
  }

  async alarm() {
    try {
      await this.clear();
    } catch (error) {  // Cloudflare tries only a few times by itself
      await this.ctx.storage.setAlarm(Date.now() + HOUR);
    }
  }
}

/** Which logs there are: Durable Objects have no list of their own. It also keeps the number of logs small. */
export class List extends DurableObject {
  /** One after the other, so that no number is lost. (Another object can call only methods, not a field with a function.) */
  admit(id, first, from) {
    return this.ctx.blockConcurrencyWhile(() => this.count(id, first, from));
  }

  async count(id, first, from) {
    const store = this.ctx.storage, today = Math.floor(first / (24 * HOUR));
    if (await store.getAlarm() === null) await store.setAlarm(first + HOUR);
    let { live = 0, day = 0, news = 0, salt = "" } = await store.get("count") ?? {};
    if (day !== today) {  // a new day: forget who sent. The new salt makes other numbers
      await this.forgetSenders();
      [day, news, salt] = [today, 0, crypto.randomUUID()];
      await store.put("count", { live, day, news, salt });
    }
    const who = `from:${(await sha256(salt + from)).slice(0, 24)}`, sent = await store.get(who) ?? 0;
    if (sent >= LIMITS.sender || news >= LIMITS.day) return 429;
    if (live >= LIMITS.live) return 507;
    await store.put({ count: { live: live + 1, day, news: news + 1, salt }, [who]: sent + 1, [this.name(id, first)]: true });
    return 201;
  }

  async forgetSenders() {
    for (let names; (names = [...(await this.ctx.storage.list({ prefix: "from:", limit: 128 })).keys()]).length;)
      await this.ctx.storage.delete(names);
  }

  name = (id, first) => `log:${String(first).padStart(15, "0")}:${id}`;

  async forget(id, first) {
    await this.ctx.blockConcurrencyWhile(async () => {
      const store = this.ctx.storage, count = await store.get("count");
      if (await store.delete(this.name(id, first)) && count)
        await store.put("count", { ...count, live: Math.max(0, count.live - 1) });
    });
  }

  /** At most 1000, the oldest first. For more: `after` is the name of the last one. */
  async list(after) {
    const old = this.name("~", Date.now() - LIMITS.keep);  // alarm() deletes these names some hours later
    const startAfter = /^log:\d{15}:[0-9a-f]{32}$/.test(after) && after > old ? after : old;
    const found = await this.ctx.storage.list({ prefix: "log:", limit: 1000, startAfter });
    return [...found.keys()].map((name) => ({ name, id: name.slice(20), first: Number(name.slice(4, 19)) }));
  }

  /** Every six hours: forget old logs, and count the others again, so that a wrong number repairs itself. */
  async alarm() {
    const store = this.ctx.storage;
    await store.setAlarm(Date.now() + 6 * HOUR);
    await this.ctx.blockConcurrencyWhile(async () => {
      const end = `log:${String(Date.now() - LIMITS.keep + 1).padStart(15, "0")}`;
      for (let old; (old = [...(await store.list({ prefix: "log:", end, limit: 128 })).keys()]).length;) await store.delete(old);
      const count = await store.get("count"), live = (await store.list({ prefix: "log:" })).size;
      if (count && Math.floor(Date.now() / (24 * HOUR)) !== count.day) await this.forgetSenders();
      if (count) await store.put("count", { ...count, live });
      if (!live && !(await store.list({ prefix: "from:", limit: 1 })).size) await store.deleteAlarm();
    });
  }
}
