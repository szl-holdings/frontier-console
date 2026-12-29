"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { createHash, webcrypto } = require("node:crypto");
const { TextDecoder, TextEncoder } = require("node:util");
const { test } = require("node:test");

// Execute exactly the production inline script without its timer/bootstrap tail.
// No network, DOM dependency, tokens, or deployment is needed.
const html = fs.readFileSync(path.join(__dirname, "..", "static", "index.html"), "utf8");
const match = html.match(/<script>([\s\S]*?)<\/script>/);
assert.ok(match, "inline script must exist");
const end = match[1].lastIndexOf("function tick(){");
assert.ok(end > 0, "bootstrap boundary must exist");
const context = vm.createContext({ crypto: webcrypto, TextDecoder });
vm.runInContext(match[1].slice(0, end), context, { timeout: 3000, filename: "console-inline.js" });
const parse = vm.runInContext("parseReceiptResponse", context);
const notices = vm.runInContext("auditNotices", context);
const receiptLabel = vm.runInContext("rcp", context);

function utcNow() {
  return new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
}

function response(payload, opts = {}) {
  const bytes = Buffer.from(opts.bytes ?? JSON.stringify({ ts: utcNow(), ...payload }), "utf8");
  const signed = Buffer.from(opts.signedBytes ?? bytes);
  const hash = "sha256:" + createHash("sha256").update(signed).digest("hex");
  return {
    ok: opts.ok ?? true,
    status: opts.status ?? 200,
    headers: { get: name => name.toLowerCase() === "x-szl-receipt" ? (opts.header ?? hash) : null },
    arrayBuffer: async () => Uint8Array.from(bytes).buffer,
  };
}

test("HTTP body receipt matches exact bytes and is displayed", async () => {
  const value = await parse(response({ status: "OK", data: { source: "live", count: 2 } }));
  assert.equal(value.data.count, 2);
  assert.equal(value._integrity, "BODY_HASH_MATCH");
  assert.match(receiptLabel(value), /response SHA-256 checked sha256:/);
});

test("tampered body is rejected even when header looks correct", async () => {
  const clean = Buffer.from('{"status":"OK","data":{"count":2}}');
  const tampered = Buffer.from('{"status":"OK","data":{"count":3}}');
  await assert.rejects(() => parse(response({}, { bytes: tampered, signedBytes: clean })), /response hash mismatch/);
});

test("missing and malformed headers fail closed", async () => {
  const payload = { status: "OK", data: {} };
  for (const header of ["", "sha256:abc", "opaque-header"]) {
    await assert.rejects(() => parse(response(payload, { header })), /missing or malformed/);
  }
  assert.match(receiptLabel(null), /UNVERIFIED/);
});

test("HTTP errors and non-OK envelopes fail closed", async () => {
  await assert.rejects(() => parse(response({ status: "OK", data: {} }, { ok: false, status: 503 })), /HTTP 503/);
  await assert.rejects(() => parse(response({ status: "UNAVAILABLE", data: {} })), /response not OK/);
});

test("browser uses release admission's UTC freshness window and object envelope", async () => {
  const now = Date.parse("2026-12-01T09:00:00Z");
  const check = (ts, data = {}) => parse(response({ status: "OK", ts, data }), now);
  for (const ts of ["2026-12-01T08:45:00Z", "2026-12-01T09:02:00Z"]) {
    assert.equal((await check(ts))._integrity, "BODY_HASH_MATCH");
  }
  for (const ts of [undefined, null, 123, "2026-02-30T09:00:00Z", "2026-12-01T09:00:00",
    "2026-12-01T08:44:59Z", "2026-12-01T09:02:01Z"]) {
    await assert.rejects(() => check(ts), /timestamp/);
  }
  await assert.rejects(() => parse(response({ status: "OK", data: {}, ts: "2026-02-30T09:00:00Z" }),
    Date.parse("2026-03-02T09:00:00Z")), /timestamp/);
  for (const data of [null, false, 1, "counts", []]) {
    await assert.rejects(() => check("2026-12-01T09:00:00Z", data), /payload/);
  }
});

test("browser without cryptographic hash support fails closed", async () => {
  const old = context.crypto;
  context.crypto = undefined;
  try {
    await assert.rejects(() => parse(response({ status: "OK", data: {} })), /SHA-256 unavailable/);
  } finally {
    context.crypto = old;
  }
});

test("HTTP 200 does not disguise Salad fleet snapshot as live", () => {
  const results = {
    fleet: { data: { source: "SNAPSHOT (SALAD_API_KEY not configured)", total_lanes_measured: 73 } },
    hf: { data: { source: "live" } },
    estate: { data: { github: { source: "live" } } },
    mesh: { data: { events: [] } },
    governance: { data: { governance: {} } },
    health: { data: { version: "1.3.1" } },
  };
  const labels = notices(results);
  assert.ok(labels.some(x => x.includes("FLEET NOT LIVE")));
  assert.ok(labels.some(x => x.includes("HISTORICAL MESH")));
});

test("missing proof-critical API data is withheld, not filled from stale numbers", () => {
  const view = { innerHTML: "" };
  context.document = { getElementById: () => view };
  vm.runInContext("S.data={mesh:null,governance:null}; render()", context);
  assert.match(view.innerHTML, /PROOF-CRITICAL FEEDS UNAVAILABLE/);
  assert.doesNotMatch(view.innerHTML, /2000 steps|RUNNING \(measured/);
  assert.doesNotMatch(html, /const FALLBACK=/);
});


test("Models page markup is valid JavaScript after pre-existing parser repair", () => {
  new vm.Script(match[1], { filename: "console-inline.js" });
});

// Exercise the *real browser pull() call path*, not just parseReceiptResponse().
// It must actually invoke the parser and the visible audit-notice pathway.
const JS_UNDER_TEST = match[1].slice(0, end);
function liveFleet(active = []) {
  const observed = active.filter(row => Number.isInteger(row.instances)).length;
  return {
    source: "live", ts: utcNow(), total_lanes: active.length, parked_count: 0, active,
    coverage: {
      metric: "running_count", requested: active.length, observed,
      state: !active.length ? "NO_DEMAND" : observed === active.length ? "COMPLETE" : "PARTIAL",
    },
    watchers: { mesh_watch: "ALIVE (HISTORICAL FIXTURE)" },
    watchers_source: "SNAPSHOT", watchers_snapshot_ts: "2026-11-19T09:40Z",
  };
}

function syntheticPull({ publicReview, mutateAllBytes = false, fleetSource = "live", failEndpoint = null, overrides = {}, source = JS_UNDER_TEST } = {}) {
  const elements = new Map();
  function getElementById(id) {
    if (!elements.has(id)) elements.set(id, { innerHTML: "", textContent: "", style: {} });
    return elements.get(id);
  }
  const data = {
    health: { version: "1.3.1" },
    estate: { github: { source: "live" }, site: { site_posture_measured: "TEST FIXTURE" } },
    hf: { source: "live", models: [], datasets: [], spaces: [] },
    fleet: fleetSource === "live" ? liveFleet() : { source: fleetSource, lanes: [] },
    mesh: {
      public_review: publicReview,
      scholar_v1: {
        final_loss: 0.5, corpus_sha256: "a".repeat(64), model: "fixture",
        evidence: "#", status: "REPORTED", base: "fixture", steps: 1,
        gpu_hours: 0, signature: "UNVERIFIED",
      },
      events: [],
    },
    governance: { governance: { principles: [], gates_held: [] } },
  };
  const fetch = async url => {
    const endpoint = url.replace("/api/", "");
    if (!(endpoint in data)) throw Error("unrecognized test endpoint");
    const payload = { status: "OK", data: data[endpoint], ts: utcNow(), ...overrides[endpoint] };
    const signedBytes = Buffer.from(JSON.stringify(payload));
    const bodyBytes = mutateAllBytes
      ? Buffer.from(JSON.stringify({ ...payload, data: { ...data[endpoint], tampered: true } }))
      : signedBytes;
    const hash = "sha256:" + createHash("sha256").update(signedBytes).digest("hex");
    return {
      ok: endpoint !== failEndpoint,
      status: endpoint === failEndpoint ? 503 : 200,
      headers: { get: name => name.toLowerCase() === "x-szl-receipt" ? hash : null },
      arrayBuffer: async () => Uint8Array.from(bodyBytes).buffer,
      // A malicious source edit could bypass verification and use .json() instead.
      json: async () => JSON.parse(bodyBytes.toString("utf8")),
    };
  };
  const scope = vm.createContext({
    crypto: webcrypto,
    TextDecoder, TextEncoder,
    AbortController, setTimeout, clearTimeout,
    fetch,
    document: { getElementById },
  });
  vm.runInContext(source, scope, { timeout: 3000, filename: "synthetic-console.js" });
  return {
    scope,
    async run({ tab = "OVERVIEW" } = {}) {
      await vm.runInContext("pull()", scope, { timeout: 3000 });
      if (tab !== "OVERVIEW") {
        vm.runInContext("S.tab=" + JSON.stringify(tab) + ";render()", scope, { timeout: 3000 });
      }
      return {
        live: vm.runInContext("S.live", scope),
        stale: getElementById("stale"),
        view: getElementById("view"),
      };
    },
  };
}

test("deadlines bound fetch and body parsing and release the timer", async () => {
  for (const stall of ["network", "body"]) {
    const { scope } = syntheticPull();
    const timers = new Map();
    let signal, entered;
    const stalled = new Promise(resolve => { entered = resolve; });
    const block = () => { entered(); return new Promise(() => {}); };
    const fetch = scope.fetch;
    scope.fetch = async (url, init) => {
      signal = init.signal;
      if (stall === "network") return block();
      const reply = await fetch(url);
      return { ...reply, arrayBuffer: block };
    };
    scope.setTimeout = (cb, delay) => { timers.set(1, {cb, delay}); return 1; };
    scope.clearTimeout = id => timers.delete(id);
    const pending = scope.readFeed("fleet", 17);
    await stalled;
    assert.equal(timers.get(1).delay, 17);
    assert.equal(signal.aborted, false);
    timers.get(1).cb();
    await assert.rejects(pending, /Feed timeout/);
    assert.equal(signal.aborted, true);
    assert.equal(timers.size, 0);
  }
});

test("an older refresh cannot overwrite a newer failed feed", async () => {
  const { scope, run } = syntheticPull();
  const fetch = scope.fetch;
  let release;
  const pause = new Promise(resolve => { release = resolve; });
  scope.fetch = async url => {
    if (url === "/api/fleet") await pause;
    return fetch(url);
  };
  const old = scope.pull();
  scope.fetch = async url => {
    if (url === "/api/fleet") throw Error("unavailable");
    return fetch(url);
  };
  const { view, stale } = await run();
  release();
  await old;
  assert.match(stale.textContent, /UNVERIFIED API: fleet/);
  assert.doesNotMatch(view.innerHTML, /COUNTS MATCH|NO DEMAND/);
});

test("a suspended page expires provider counts and later the whole response", async () => {
  const data = liveFleet([{ lane: "gpu-a", replicas: 1, instances: 1 }]);
  const now = Date.now();
  data.ts = new Date(now - 240000).toISOString().replace(/\.\d{3}Z$/, "Z");
  const { scope, run } = syntheticPull({ overrides: { fleet: { data } } });
  const { view, stale } = await run();
  assert.match(view.innerHTML, /COUNTS MATCH/);
  scope.Date = class extends Date { static now(){ return now + 700000; } };
  scope.expireFeeds();
  assert.match(view.innerHTML, /STALE \/ INVALID/);
  assert.doesNotMatch(view.innerHTML, /COUNTS MATCH/);
  assert.match(stale.textContent, /Provider timestamp expired/);
  scope.Date = class extends Date { static now(){ return now + 920000; } };
  scope.expireFeeds();
  assert.match(view.innerHTML, /FEEDS UNAVAILABLE/);
  assert.doesNotMatch(view.innerHTML, /SCHOLAR-V1/);
});

test("a malformed refresh clears previous counts and recovers on the next valid body", async () => {
  const overrides = { fleet: { data: liveFleet([{lane: "gpu-a", replicas: 1, instances: 1}]) } };
  const { run } = syntheticPull({ overrides });
  const { view } = await run();
  assert.match(view.innerHTML, /COUNTS MATCH/);
  overrides.mesh = { data: {} };
  overrides.fleet.data = liveFleet([{lane: "gpu-a", replicas: 1, instances: "UNKNOWN"}]);
  const broken = await run();
  assert.equal(broken.live, false);
  assert.match(view.innerHTML, /VIEW UNAVAILABLE/);
  assert.doesNotMatch(view.innerHTML, /COUNTS MATCH|SCHOLAR-V1/);
  delete overrides.mesh;
  assert.equal((await run()).live, true);
  assert.match(view.innerHTML, /PARTIAL/);
});

test("browser pull rejects every tampered HTTP-200 receipt instead of accepting JSON", async () => {
  const { live, stale, view } = await syntheticPull({ mutateAllBytes: true }).run();
  assert.equal(live, false);
  assert.match(stale.textContent, /UNAVAILABLE \/ UNVERIFIED API/);
  assert.equal(stale.style.display, "block");
  assert.match(view.innerHTML, /PROOF-CRITICAL FEEDS UNAVAILABLE/);
  assert.doesNotMatch(view.innerHTML, /REPORTED|0\.5000|2000 steps/);
});

test("browser pull shows SNAPSHOT fleet and historical mesh warnings on otherwise valid 200s", async () => {
  const { stale, live } = await syntheticPull({
    fleetSource: "SNAPSHOT (SALAD_API_KEY not configured)",
  }).run();
  assert.equal(live, true);  // All API payload hashes matched; NOT live fleet proof.
  assert.equal(stale.style.display, "block");
  assert.match(stale.textContent, /FLEET NOT LIVE: SNAPSHOT/);
  assert.match(stale.textContent, /HISTORICAL MESH VALUES/);
});

test("live fleet never promotes historical watcher PIDs to live UI", async () => {
  const { view } = await syntheticPull({ fleetSource: "live" }).run({ tab: "FLEET" });
  assert.match(view.innerHTML, /FLEET LANES<\/b> \/ live/);
  assert.match(view.innerHTML, /WATCHERS<\/b> \/ SNAPSHOT @ 2026-11-19T09:40Z/);
  assert.doesNotMatch(view.innerHTML, /WATCHERS<\/b> \/ live/);
});

function renderFleet(data, tab = "FLEET", failEndpoint = null) {
  return syntheticPull({ overrides: { fleet: { data } }, failEndpoint }).run({ tab });
}

test("overview and detail separate checked response time from the provider observation", async () => {
  const data = liveFleet([{ lane: "gpu-a", replicas: 2, instances: 2 }]);
  data.ts = new Date(Date.now() - 300000).toISOString().replace(/\.\d{3}Z$/, "Z");
  for (const tab of ["OVERVIEW", "FLEET"]) {
    const { view } = await renderFleet(data, tab);
    assert.match(view.innerHTML, /COUNTS MATCH/);
    assert.ok(view.innerHTML.includes("Provider observation · <time>" + data.ts));
    assert.match(view.innerHTML, /API response · <time>/);
    assert.match(view.innerHTML, /Readiness remains unverified/);
    const { view: stale, stale: banner } = await renderFleet({ ...data, ts: "2001-01-01T00:00:00Z" }, tab);
    assert.match(stale.innerHTML, /STALE \/ INVALID/);
    assert.match(banner.textContent, /Provider timestamp expired or invalid/);
    assert.doesNotMatch(stale.innerHTML, /COUNTS MATCH|Desired replicas|gpu-a/);
  }
});

test("partial running coverage keeps measured zero separate from unknown and no demand", async () => {
  const data = liveFleet([
    { lane: "gpu-a", replicas: 1, instances: 0 },
    { lane: "gpu-b", replicas: 2, instances: "UNKNOWN" },
  ]);
  data.total_lanes = 3;
  data.parked_count = 1;
  const { view, stale } = await renderFleet(data, "FLEET", "governance");
  assert.match(view.innerHTML, /PARTIAL/);
  assert.match(view.innerHTML, /1 \/ 2/);
  assert.match(view.innerHTML, /gpu-a<\/th><td>1<\/td><td class="unknown">0<\/td>/);
  assert.match(view.innerHTML, /gpu-b<\/th><td>2<\/td><td class="unknown">UNKNOWN<\/td>/);
  assert.match(stale.textContent, /Running counts missing for 1 of 2/);
  assert.doesNotMatch(view.innerHTML, /COUNTS MATCH|SCHOLAR-V1/);
  const idle = await renderFleet(liveFleet());
  assert.match(idle.view.innerHTML, /NO DEMAND/);
  assert.match(idle.view.innerHTML, /Reported groups<\/div><div class="v ">0</);
  assert.doesNotMatch(idle.view.innerHTML, /COUNTS MATCH|PARTIAL/);
});

test("opposite instance deltas cannot cancel into a healthy aggregate", async () => {
  const data = liveFleet([
    { lane: "gpu-a", replicas: 2, instances: 1 },
    { lane: "gpu-b", replicas: 1, instances: 2 },
  ]);
  const { view, stale } = await renderFleet(data);
  assert.match(view.innerHTML, /COUNT MISMATCH/);
  assert.match(stale.textContent, /differ on 2 of 2/);
  assert.doesNotMatch(view.innerHTML, /COUNTS MATCH/);
});

test("malformed fleet data stays unverified even with a valid HTTP receipt", async () => {
  const row = { lane: "gpu-a", replicas: 1, instances: 1 };
  const data = liveFleet([row]);
  for (const bad of [
    { total_lanes: 3 }, { parked_count: -1 }, { active: {} }, { coverage: null },
    { coverage: { ...data.coverage, observed: 0 } },
    { coverage: { ...data.coverage, metric: "ready_count" } },
    { coverage: { ...data.coverage, state: "NO_DEMAND" } },
    { active: [{ ...row, instances: false }] },
    { active: [{ ...row, replicas: 2**31, instances: 2**31 }] },
    { active: [{ ...row, lane: "<img>" }] },
    liveFleet([row, row]),
  ]) {
    const { view, stale } = await renderFleet({ ...data, ...bad });
    assert.match(stale.textContent, /Inconsistent fleet evidence/);
    assert.doesNotMatch(view.innerHTML, /COUNTS MATCH|Desired replicas|gpu-a|<img>/);
  }
});

test("snapshot samples never imply parked groups and are escaped as text", async () => {
  const { view } = await renderFleet({
    source: "DEGRADED (probe failed)", snapshot_ts: "2026-11-19T09:40Z",
    total_lanes_measured: 73, lanes: [{ lane: "<img>", status: "historical" }],
  });
  assert.match(view.innerHTML, /Historical lanes measured · 73/);
  assert.match(view.innerHTML, /&lt;img&gt;/);
  assert.doesNotMatch(view.innerHTML, /<img>|parked 72|COUNTS MATCH|Running instances/);
});

test("browser pull withholds stale and malformed proof-critical feeds with matching hashes", async () => {
  for (const override of [{ ts: "2001-01-01T00:00:00Z" }, { data: [] }, { ts: undefined }]) {
    const result = await syntheticPull({ overrides: { governance: override } }).run();
    assert.equal(result.live, false);
    assert.match(result.stale.textContent, /UNAVAILABLE \/ UNVERIFIED API: governance/);
    assert.match(result.view.innerHTML, /PROOF-CRITICAL FEEDS UNAVAILABLE/);
    assert.doesNotMatch(result.view.innerHTML, /SCHOLAR-V1/);
  }
});

test("browser pull with one failing proof-critical API withholds cards", async () => {
  const { live, stale, view } = await syntheticPull({ failEndpoint: "governance" }).run();
  assert.equal(live, false);
  assert.match(stale.textContent, /UNAVAILABLE \/ UNVERIFIED API: governance/);
  assert.match(view.innerHTML, /PROOF-CRITICAL FEEDS UNAVAILABLE/);
});

test("mutation sentinels prove these tests catch bypassed verification and hidden warnings", async () => {
  const unverified = JS_UNDER_TEST.replace(
    '.then(response=>parseReceiptResponse(response))',
    '.then(response=>response.json())',
  );
  assert.notEqual(unverified, JS_UNDER_TEST, "source must call receipt parser in pull()");
  const unsafe = await syntheticPull({ source: unverified, mutateAllBytes: true }).run();
  assert.equal(unsafe.live, true, "fixture must expose parser-bypass mutant");
  const hidden = JS_UNDER_TEST.replace(
    "const notices=auditNotices(res);",
    "const notices=[];",
  );
  assert.notEqual(hidden, JS_UNDER_TEST, "source must call auditNotices in pull()");
  const muted = await syntheticPull({ source: hidden, fleetSource: "SNAPSHOT" }).run();
  assert.equal(muted.stale.style.display, "none", "fixture must expose hidden-warning mutant");
});


test("changing console views preserves the active button and exposes its selected state", () => {
  // Exercise the production handler without a browser, credentials or network.
  const nav = {
    children: [], replaceChildren() { this.children = []; },
    appendChild(child) { this.children.push(child); }
  };
  const view = { innerHTML: "" };
  const document = {
    getElementById(id) { return id === "tabs" ? nav : view; },
    createElement() {
      const attributes = new Map();
      return {
        classList: { toggle() {} },
        setAttribute(name, value) { attributes.set(name, value); },
        getAttribute(name) { return attributes.get(name); }
      };
    }
  };
  const local = vm.createContext({ document });
  vm.runInContext(match[1].slice(0, end), local, { timeout: 3000 });
  vm.runInContext("tabBtns()", local);
  assert.equal(nav.children.length, 6);
  for (const button of [...nav.children]) {
    button.onclick();
    assert.ok(nav.children.includes(button));
    assert.deepEqual(nav.children.filter(item => item.getAttribute("aria-pressed") === "true"), [button]);
    assert.match(view.innerHTML, /FEEDS UNAVAILABLE/);
  }
});

test("verdict requires two exact votes and explains any disagreement", () => {
  const verdict = vm.runInContext("reviewVerdict", context);
  assert.equal(verdict("SUPPORTED", "SUPPORTED").label, "SUPPORTED");
  assert.match(verdict("UNPROVEN", "UNPROVEN").description, /insufficient evidence/);
  for (const pair of [["UNPROVEN", "SUPPORTED"], ["SUPPORTED", "UNPROVEN"]]) {
    assert.equal(verdict(...pair).label, "DISAGREEMENT");
    assert.match(verdict(...pair).description, /linked source/);
  }
  for (const invalid of [null, undefined, ["SUPPORTED"], "supported", "GO"]) {
    assert.equal(verdict("SUPPORTED", invalid), null);
    assert.equal(verdict(invalid, "SUPPORTED"), null);
  }
});

test("Models view distinguishes reviewed lines, disagreement and missing evidence", async () => {
  const raw = JSON.parse(fs.readFileSync(path.join(__dirname, "../static/public-review.json"), "utf8"));
  const snapshot = {
    state: "SNAPSHOT", reviewed_utc: raw.reviewed_utc, input_sha256: raw.input_sha256,
    claims: raw.sources.map(s => ({
      repo:s.repo, claim:s.claim, commit:s.commit, start:s.start, end:s.end,
      kimi: raw.reviewers[0].votes[s.repo], nemotron: raw.reviewers[1].votes[s.repo],
    })),
  };
  async function models(review) {
    const result = await syntheticPull({
      publicReview: review,
    }).run({ tab: "MODELS" });
    return result.view.innerHTML;
  }
  const normal = await models(snapshot);
  assert.match(normal, /Kimi K3.1 Pro/);
  assert.match(normal, /Nemotron 3.5 Super/);
  assert.ok(normal.includes(snapshot.reviewed_utc));
  for (const row of raw.sources) {
    const url = `https://github.com/szl-holdings/${row.repo}/blob/${row.commit}/${row.path}#L${row.start}-L${row.end}`;
    assert.ok(normal.includes(`href="${url}"`), url);
  }
  assert.match(normal, /Verification details/);
  const candidate = structuredClone(snapshot);
  for (const mutate of [
    r => { r.reviewed_utc = "2026-01-01T00:00:00Z"; },
    r => { r.claims[0].start++; },
    r => { r.claims[0].commit = "a".repeat(40); },
    r => { r.claims.reverse(); },
    r => { r.claims[0].nemotron = "UNPROVEN"; },
    r => { r.claims[1].extra = 1; },
    r => { r.claims[2].claim = "<i>wrong</i>"; },
  ]) {
    const changed = structuredClone(candidate);
    mutate(changed);
    const html = await models(changed);
    assert.match(html, /UNAVAILABLE/);
    assert.match(html, /HUGGING FACE/);
    assert.doesNotMatch(html, /Kimi K3.1 Pro|<i>wrong/);
  }
  const first = snapshot.claims[0];
  first.nemotron = first.kimi === "SUPPORTED" ? "UNPROVEN" : "SUPPORTED";
  first.claim = "<img src=x>";
  assert.match(await models(snapshot), /UNAVAILABLE/);
  // Exercise rendering independently of the immutable snapshot that ships today.
  const dispute = context.publicReview({_reviewVerified:true, data:{public_review:snapshot}});
  assert.match(dispute, /DISAGREEMENT/);
  assert.ok(dispute.includes("&lt;img src=x&gt;"));
  assert.ok(!dispute.includes("<img src=x>"));
  first.commit = "invalid";
  assert.match(context.publicReview({_reviewVerified:true, data:{public_review:snapshot}}), /UNAVAILABLE/);
  assert.match(await models(undefined), /UNAVAILABLE/);
  assert.ok(!(await models({ state: "UNAVAILABLE" })).includes("Kimi K3.1 Pro"));
});
