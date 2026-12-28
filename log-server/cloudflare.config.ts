// How Cloudflare runs worker.js, for the Cloudflare CLI ("cf"). Nothing in this file is secret.
import { bindings, defineConfig, exports } from "cf/config";

const name = "voicecaption-logs";

export default defineConfig({
  worker: {
    name,
    entrypoint: "worker.js",
    compatibilityDate: "2026-12-01",
    domains: ["app.dannydeaf.com"],
    workersDev: false,
    previewUrls: false,
    // Must stay off: these logs of Cloudflare can keep the internet address of a sender.
    observability: { logs: { enabled: false, invocationLogs: false }, traces: { enabled: false } },
    env: {
      LOGS: bindings.durableObject({ worker: name, exportName: "Log" }),
      LIST: bindings.durableObject({ worker: name, exportName: "List" }),
      READ_CHECK: bindings.secret(),
    },
    exports: {
      Log: exports.durableObject({ storage: "sqlite" }),
      List: exports.durableObject({ storage: "sqlite" }),
    },
  },
});
