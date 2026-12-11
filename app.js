"use strict";

const TIMEOUT_MS = 8000;
const SLOW_MS = 1200;
const CONCURRENCY = 8;
const PAGE_SIZE = 20; // chains per page; only the visible page is checked
// How many blocks/slots behind the best endpoint before we flag "behind".
const LAG_LIMIT = { evm: 30, solana: 300, default: 10 };

const TYPE_LABELS = {
  evm: "EVM", solana: "Solana", ton: "TON", bitcoin: "Bitcoin", cosmos: "Cosmos",
  tron: "TRON", near: "NEAR", sui: "Sui", aptos: "Aptos", substrate: "Substrate",
};

const state = {
  chains: [],
  results: new Map(), // url -> {status, latency, height, error}
  page: 1,
  queue: [], // [chain, ep] waiting to be checked
  busy: new Set(), // urls queued or in flight
};

const $ = (s) => document.querySelector(s);
const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const k of kids) n.append(k?.nodeType ? k : document.createTextNode(k ?? ""));
  return n;
};

// ---------- probes: each returns a block height (number) ----------

async function timedFetch(url, opts = {}) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
  try {
    return await fetch(url, { ...opts, signal: ctrl.signal, cache: "no-store" });
  } finally {
    clearTimeout(t);
  }
}

async function jsonRpc(url, method, params = []) {
  const res = await timedFetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const j = await res.json();
  if (j.error) throw new Error(j.error.message || "RPC error");
  return j.result;
}

async function getJson(url, opts) {
  const res = await timedFetch(url, opts);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

const PROBES = {
  evm: async (u) => parseInt(await jsonRpc(u, "eth_blockNumber"), 16),
  solana: async (u) => Number(await jsonRpc(u, "getSlot")),
  near: async (u) => (await jsonRpc(u, "block", { finality: "final" })).header.height,
  sui: async (u) => Number(await jsonRpc(u, "sui_getLatestCheckpointSequenceNumber")),
  substrate: async (u) => parseInt((await jsonRpc(u, "chain_getHeader")).number, 16),
  cosmos: async (u, ep) =>
    ep.api === "rest" // Cosmos SDK REST (LCD) endpoint; otherwise CometBFT RPC
      ? Number((await getJson(`${u}/cosmos/base/tendermint/v1beta1/blocks/latest`)).block.header.height)
      : Number((await getJson(`${u}/status`)).result.sync_info.latest_block_height),
  ton: async (u) => (await getJson(`${u}/getMasterchainInfo`)).result.last.seqno,
  aptos: async (u) => Number((await getJson(u)).block_height),
  tron: async (u) =>
    (await getJson(`${u}/wallet/getnowblock`, { method: "POST" })).block_header.raw_data.number,
  bitcoin: async (u) => {
    const res = await timedFetch(`${u}/blocks/tip/height`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return Number(await res.text());
  },
};

async function check(chain, ep) {
  if (ep.browser === false) {
    state.results.set(ep.url, { status: "server", error: "Blocks browser requests; works from servers and wallets." });
    return renderChain(chain);
  }
  state.results.set(ep.url, { status: "checking" });
  renderChain(chain);
  const t0 = performance.now();
  let r;
  try {
    const height = await PROBES[chain.type](ep.url, ep);
    if (!Number.isFinite(height)) throw new Error("Bad response");
    r = { status: "ok", latency: Math.round(performance.now() - t0), height };
  } catch (e) {
    const msg = e.name === "AbortError" ? "Timed out" : e.message;
    // fetch() throws a bare TypeError for both network failures and CORS refusals.
    const status = e instanceof TypeError ? "cors" : msg === "HTTP 429" ? "limited" : "down";
    r = { status, error: msg };
  }
  state.results.set(ep.url, r);
  renderChain(chain);
  renderStats();
}

// Check every not-yet-checked endpoint on the current page. Leaving a page drops its
// queued (not started) checks, so only what you're looking at gets pinged.
function checkPage({ force = false } = {}) {
  const chains = pageChains();
  if (force) for (const c of chains) for (const ep of c.endpoints) if (!state.busy.has(ep.url)) state.results.delete(ep.url);
  for (const [, ep] of state.queue) state.busy.delete(ep.url);
  state.queue = [];
  for (const c of chains) for (const ep of c.endpoints) {
    if (state.results.has(ep.url) || state.busy.has(ep.url)) continue;
    state.busy.add(ep.url);
    state.queue.push([c, ep]);
  }
  if (force) render();
  pump();
}

let running = 0;
function pump() {
  while (running < CONCURRENCY && state.queue.length) {
    const [c, ep] = state.queue.shift();
    running++;
    check(c, ep).finally(() => {
      running--;
      state.busy.delete(ep.url);
      renderStats();
      pump();
    });
  }
}

// ---------- derived status ----------

function effective(chain, ep) {
  const r = state.results.get(ep.url) || { status: "checking" };
  if (r.status !== "ok") return r;
  const best = Math.max(
    ...chain.endpoints.map((e) => state.results.get(e.url)).filter((x) => x?.status === "ok").map((x) => x.height),
  );
  const lag = best - r.height;
  if (lag > (LAG_LIMIT[chain.type] ?? LAG_LIMIT.default)) return { ...r, status: "behind", lag };
  if (r.latency > SLOW_MS) return { ...r, status: "slow" };
  return r;
}

const RANK = { ok: 0, slow: 1, behind: 2, server: 3, limited: 4, checking: 5, cors: 6, down: 7 };
const LABEL = {
  ok: "Online", slow: "Slow", server: "Server-only", limited: "Rate limited", behind: "Behind", checking: "Checking…",
  cors: "Unreachable / CORS", down: "Error",
};

// ---------- rendering ----------

function matches(chain, ep, q) {
  if (!q) return true;
  const hay = [chain.name, chain.id, chain.symbol, chain.chainId, ep.provider, ep.url, TYPE_LABELS[chain.type]]
    .join(" ").toLowerCase();
  return q.split(/\s+/).every((w) => hay.includes(w));
}

function visibleEndpoints(chain) {
  const q = $("#search").value.trim().toLowerCase();
  const type = $("#type").value;
  const onlyUp = $("#onlyUp").checked;
  if (type && chain.type !== type) return [];
  return chain.endpoints
    .map((ep) => ({ ep, r: effective(chain, ep) }))
    .filter(({ ep, r }) => matches(chain, ep, q) && (!onlyUp || ["ok", "slow", "server", "checking"].includes(r.status)))
    .sort((a, b) => RANK[a.r.status] - RANK[b.r.status] || (a.r.latency ?? 1e9) - (b.r.latency ?? 1e9));
}

function latClass(ms) {
  return ms < 400 ? "lat-fast" : ms < SLOW_MS ? "lat-mid" : "lat-slow";
}

// Chains that pass the filters, then the slice for the current page.
function filteredChains() {
  return state.chains.filter((c) => visibleEndpoints(c).length);
}

function pageCount(n) {
  return Math.max(1, Math.ceil(n / PAGE_SIZE));
}

function pageChains() {
  const all = filteredChains();
  state.page = Math.min(state.page, pageCount(all.length));
  return all.slice((state.page - 1) * PAGE_SIZE, state.page * PAGE_SIZE);
}

function goTo(page) {
  state.page = page;
  render();
  checkPage();
  window.scrollTo({ top: 0 });
}

function pager(total) {
  const pages = pageCount(total);
  if (pages <= 1) return "";
  const p = state.page;
  const btn = (label, to, title) =>
    el("button", { onclick: () => goTo(to), title, ...(to < 1 || to > pages || to === p ? { disabled: "" } : {}) }, label);
  const jump = el("select", { onchange: (e) => goTo(Number(e.target.value)), "aria-label": "Page" });
  for (let i = 1; i <= pages; i++) {
    const o = el("option", { value: i }, `Page ${i}`);
    if (i === p) o.selected = true;
    jump.append(o);
  }
  return el("nav", { class: "pager" },
    btn("«", 1, "First page"), btn("‹ Prev", p - 1, "Previous page"),
    jump, el("span", { class: "of" }, `of ${pages}`),
    btn("Next ›", p + 1, "Next page"), btn("»", pages, "Last page"));
}

function rateLimit(ep) {
  const rl = ep.rateLimit;
  // Nearly every free RPC is rate-limited; a missing figure means the provider doesn't say.
  if (!rl) {
    return el("div", { class: "rl rl-unknown", title: "Free public RPCs are almost always rate-limited. This provider doesn't publish its limit or report it in response headers." },
      el("span", { class: "rl-label" }, "Limit"), "not published");
  }
  const box = el("div", { class: "rl" }, el("span", { class: "rl-label" }, "Limit"), rl.text);
  if (rl.source === "docs") {
    box.title = `From the provider's own docs${rl.checked ? `, checked ${rl.checked}` : ""}`;
    if (rl.url) box.append(" ", el("a", { href: rl.url, target: "_blank", rel: "noopener" }, "docs ↗"));
  } else {
    box.title = "Reported in this endpoint's response headers when the list was last updated";
  }
  return box;
}

function chainCard(chain) {
  const rows = visibleEndpoints(chain);
  if (!rows.length) return null;
  const head = el("div", { class: "chain-head" },
    el("h2", {}, chain.name),
    el("span", { class: "tag" }, TYPE_LABELS[chain.type]),
    chain.chainId ? el("span", { class: "tag" }, `Chain ID ${chain.chainId}`) : "",
    el("span", { class: "tag" }, chain.symbol),
    el("span", { class: "spacer" }),
    chain.explorer ? el("a", { href: chain.explorer, target: "_blank", rel: "noopener" }, "Explorer ↗") : "",
  );
  const tbody = el("tbody");
  for (const { ep, r } of rows) {
    const title = r.error || (r.lag ? `${r.lag} blocks behind the best endpoint` : "");
    tbody.append(el("tr", {},
      el("td", {}, el("span", { class: `status s-${r.status}`, title }, el("span", { class: "dot" }), LABEL[r.status])),
      el("td", { class: "url" }, ep.url, rateLimit(ep)),
      el("td", { class: "hide-sm" }, ep.provider),
      el("td", { class: `num ${r.latency ? latClass(r.latency) : ""}` }, r.latency ? `${r.latency} ms` : "—"),
      el("td", { class: "num hide-sm" }, r.height != null ? r.height.toLocaleString("en-US") : "—"),
      el("td", { class: "actions" },
        el("button", { onclick: () => copy(ep.url), title: "Copy URL" }, "Copy"), " ",
        chain.type === "evm"
          ? el("button", { onclick: () => addToWallet(chain, ep), title: "Add network to your wallet" }, "Add")
          : "", " ",
        el("button", { onclick: () => check(chain, ep), title: "Check again" }, "↻"),
      ),
    ));
  }
  return el("section", { class: "chain", id: `chain-${chain.id}` }, head,
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {},
        el("th", {}, "Status"), el("th", {}, "Endpoint"), el("th", { class: "hide-sm" }, "Provider"),
        el("th", {}, "Latency"), el("th", { class: "hide-sm" }, "Height"), el("th", {}, ""))),
      tbody)));
}

function renderChain(chain) {
  const old = document.getElementById(`chain-${chain.id}`);
  const card = chainCard(chain);
  if (old && card) old.replaceWith(card);
  else if (old) old.remove();
  else if (card && pageChains().includes(chain)) render(); // became visible; full render keeps order
}

function render() {
  const root = $("#chains");
  const total = filteredChains().length;
  const cards = pageChains().map(chainCard).filter(Boolean);
  root.replaceChildren(
    pager(total),
    ...(cards.length ? cards : [el("p", { class: "empty" }, "No endpoints match your filters.")]),
    pager(total),
  );
  renderStats();
}

function renderStats() {
  const tally = (chains) => {
    let eps = 0, up = 0, checking = 0;
    for (const c of chains) for (const ep of c.endpoints) {
      eps++;
      const st = state.results.get(ep.url)?.status;
      if (st === "ok" || st === "server") up++;
      else if (state.busy.has(ep.url) || st === "checking") checking++;
    }
    return { chains: chains.length, eps, up, checking };
  };
  const fmt = (n) => n.toLocaleString("en-US");
  const all = tally(state.chains);
  const page = tally(pageChains());
  $("#stats").replaceChildren(
    el("span", { class: "stat-group" }, el("span", { class: "stat-label" }, "Total"),
      el("b", {}, fmt(all.chains)), " chains · ", el("b", {}, fmt(all.eps)), " endpoints"),
    el("span", { class: "stat-group" }, el("span", { class: "stat-label" }, `Page ${state.page}`),
      el("b", {}, fmt(page.chains)), " chains · ", el("b", {}, fmt(page.eps)), " endpoints · ",
      el("b", {}, fmt(page.up)), " responding",
      page.checking ? ` · ${fmt(page.checking)} checking…` : ""),
  );
}

// ---------- actions ----------

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), 1800);
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Copied");
  } catch {
    toast("Copy failed");
  }
}

async function addToWallet(chain, ep) {
  if (!window.ethereum) return toast("No browser wallet found");
  try {
    await window.ethereum.request({
      method: "wallet_addEthereumChain",
      params: [{
        chainId: "0x" + chain.chainId.toString(16),
        chainName: chain.name,
        nativeCurrency: { name: chain.symbol, symbol: chain.symbol, decimals: chain.decimals ?? 18 },
        rpcUrls: [ep.url],
        blockExplorerUrls: chain.explorer ? [chain.explorer] : undefined,
      }],
    });
  } catch (e) {
    toast(e.message || "Wallet refused the request");
  }
}

// ---------- init ----------

async function init() {
  const data = await (await fetch("rpcs.json", { cache: "no-store" })).json();
  state.chains = data.chains;
  const types = [...new Set(state.chains.map((c) => c.type))];
  for (const t of types) $("#type").append(el("option", { value: t }, TYPE_LABELS[t] || t));
  for (const id of ["#search", "#type"]) $(id).addEventListener("input", () => goTo(1));
  $("#onlyUp").addEventListener("input", () => { render(); checkPage(); });
  $("#recheck").addEventListener("click", () => checkPage({ force: true }));
  render();
  checkPage();
}

init().catch((e) => {
  $("#chains").replaceChildren(el("p", { class: "empty" }, `Failed to load the list: ${e.message}`));
});
