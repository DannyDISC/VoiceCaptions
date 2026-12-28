// Runs worker.js on this PC, without Cloudflare and without the internet: for the tests.
//   node log-server/local.mjs <READ_CHECK>      prints the port. Everything is only in the memory.
import http from "node:http";
import { registerHooks } from "node:module";
import { pathToFileURL } from "node:url";

const CLASS = "export class DurableObject { constructor(ctx, env) { this.ctx = ctx; this.env = env; } }";
registerHooks({
  resolve: (name, context, next) => name === "cloudflare:workers"
    ? { url: "data:text/javascript," + encodeURIComponent(CLASS), shortCircuit: true } : next(name, context),
});
export const { default: worker, Log, List, LIMITS } = await import("./worker.js");

const copy = (value) => value === undefined ? undefined : structuredClone(value);

/** The parts of the storage of a Durable Object that worker.js uses, with the same rules. */
export class Storage {
  data = new Map();
  at = null;
  async get(name) { return copy(this.data.get(name)); }
  async put(name, value) {
    for (const [key, one] of typeof name === "string" ? [[name, value]] : Object.entries(name)) this.data.set(key, copy(one));
  }
  async delete(names) {
    if (Array.isArray(names) && names.length > 128) throw new Error("at most 128");
    let count = 0;
    for (const name of [names].flat()) count += this.data.delete(name);
    return Array.isArray(names) ? count : count > 0;
  }
  async list({ prefix = "", startAfter, end, limit = Infinity } = {}) {
    const names = [...this.data.keys()].filter((name) => name.startsWith(prefix) && !(startAfter && name <= startAfter)
      && !(end && name >= end)).sort();
    return new Map(names.slice(0, limit).map((name) => [name, copy(this.data.get(name))]));
  }
  async deleteAll() { this.data.clear(); }
  async getAlarm() { return this.at; }
  async setAlarm(at) { this.at = at; }
  async deleteAlarm() { this.at = null; }
}

/** While `work` runs, nothing else comes into the object. Everything that comes in is copied, as between two computers. */
class Object_ {
  constructor(kind, id, env) {
    this.gate = Promise.resolve();
    this.ctx = { id: {}, storage: new Storage(), blockConcurrencyWhile: (work) => {
      const done = this.gate.then(work);
      this.gate = done.catch(() => {});
      return done;
    } };
    this.kind = kind;
    this.env = env;
    this.sleep();
  }
  /** Cloudflare does this after some seconds without work: only the storage stays. */
  sleep() { this.one = new this.kind(this.ctx, this.env); }
  async call(name, values) {
    if (!Object.hasOwn(this.kind.prototype, name)) throw new TypeError(`"${name}" is not a method`);
    await this.gate;
    return structuredClone(await this.one[name](...structuredClone(values)));
  }
}

class Objects {
  all = new Map();
  constructor(kind, env) { this.kind = kind; this.env = env; }
  idFromName = (name) => ({ name });
  get(id) {
    if (!this.all.has(id.name)) this.all.set(id.name, new Object_(this.kind, id, this.env));
    const object = this.all.get(id.name);
    return new Proxy(object, { get: (_, name) => name in object ? object[name] : name === "then" ? undefined
      : (...values) => object.call(name, values) });
  }
}

export function makeEnv(READ_CHECK) {
  const env = { READ_CHECK };
  env.LOGS = new Objects(Log, env);
  env.LIST = new Objects(List, env);
  return env;
}

/** Cloudflare calls alarm() at the right time. Here the test does it. */
export async function ring(env) {
  for (const { all } of [env.LOGS, env.LIST]) {
    for (const one of all.values()) {
      const { storage } = one.ctx;
      while (storage.at !== null && storage.at <= Date.now()) {
        storage.at = null;
        await one.call("alarm", []);
      }
    }
  }
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const env = makeEnv(process.argv[2]);
  http.createServer(async (got, answer) => {
    const parts = [];
    for await (const part of got) parts.push(part);
    const body = ["GET", "HEAD"].includes(got.method) ? undefined : Buffer.concat(parts);
    const result = await worker.fetch(new Request(`http://localhost${got.url}`, { method: got.method, headers: got.headers, body }), env);
    answer.writeHead(result.status, Object.fromEntries(result.headers));
    answer.end(Buffer.from(await result.arrayBuffer()));
  }).listen(Number(process.argv[3] ?? 0), "127.0.0.1", function () { console.log(this.address().port); });
}
