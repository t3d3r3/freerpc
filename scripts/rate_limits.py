#!/usr/bin/env python3
"""Record each endpoint's rate limit in rpcs.json, where one can be found.

Sources, most specific first:
  - Documented limits for one endpoint, from the provider's own docs (DOCUMENTED).
  - Limits the endpoint reports in its response headers. One request (the same one the
    site uses as a health check) is sent to every endpoint and the RateLimit headers are
    read: IETF "RateLimit-Policy: 20;w=7", per-window headers such as
    "X-RateLimit-Limit-Minute: 5", or a plain "X-RateLimit-Limit" whose window can be
    worked out from a seconds-until-reset "X-RateLimit-Reset" on a fresh counter. Limits whose window can't be
    determined are skipped rather than guessed.
  - Documented limits for a whole provider (PROVIDERS), matched by hostname. Only the
    provider's own pages are used; where they say an endpoint is limited but give no
    number, that is what's shown.

Browsers usually can't read these headers (providers rarely expose them via CORS), which
is why this runs here instead of on the site. Run from the repo root after
import_chains.py:  python3 scripts/rate_limits.py
"""
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from import_chains import OUT, dump  # noqa: E402

CHECKED = "2026-12-11"  # when the docs below were last read

DOCUMENTED = {
    "https://api.mainnet-beta.solana.com": {
        "text": "100 req / 10 s per IP (40 / 10 s per method)",
        "url": "https://solana.com/docs/references/clusters",
    },
}

# (hostname regex, text, source page). Free/keyless tiers only.
PROVIDERS = [
    (r"(^|\.)drpc\.org$", "25 req / s (some networks differ)",
     "https://drpc.org/docs/howitworks/ratelimiting"),
    (r"^rpc\.ankr\.com$", "≈1,800 req / min across all public endpoints",
     "https://www.ankr.com/docs/rpc-service/service-plans/"),
    (r"(^|\.)1rpc\.io$", "200 req / day",
     "https://www.1rpc.io/"),
    (r"\.api\.pocket\.network$", "5 req / s per IP per chain",
     "https://github.com/pokt-network/pocket-api-cli/releases/tag/v0.1.0-rc.31"),
    (r"(^|\.)routeme\.sh$", "Limited per IP (number not published)",
     "https://routeme.sh/docs/api-reference/rpc/public-json-rpc-proxy-no-api-key"),
    (r"(^|\.)publicnode\.com$", "Rate-limited (number not published)",
     "https://www.publicnode.com/"),
    (r"\.gateway\.tatum\.io$", "Not published for keyless use (free plan with a key: 3 req / s)",
     "https://tatum.io/pricing"),
]


def documented(url):
    if url in DOCUMENTED:
        return {**DOCUMENTED[url], "source": "docs", "checked": CHECKED}
    host = urlparse(url).hostname or ""
    for pattern, text, page in PROVIDERS:
        if re.search(pattern, host):
            return {"text": text, "source": "docs", "url": page, "checked": CHECKED}
    return None

# The same request the site's health check sends, per chain type: (method, path, body).
def probe(chain, ep):
    t = chain["type"]
    rpc = lambda m, p=None: ("POST", "", json.dumps({"jsonrpc": "2.0", "id": 1, "method": m, "params": p or []}))
    if t == "evm":
        return rpc("eth_blockNumber")
    if t == "solana":
        return rpc("getSlot")
    if t == "substrate":
        return rpc("chain_getHeader")
    if t == "sui":
        return rpc("sui_getLatestCheckpointSequenceNumber")
    if t == "near":
        return rpc("block", {"finality": "final"})
    if t == "cosmos":
        return ("GET", "/cosmos/base/tendermint/v1beta1/blocks/latest" if ep.get("api") == "rest" else "/status", None)
    if t == "ton":
        return ("GET", "/getMasterchainInfo", None)
    if t == "aptos":
        return ("GET", "", None)
    if t == "tron":
        return ("POST", "/wallet/getnowblock", None)
    if t == "bitcoin":
        return ("GET", "/blocks/tip/height", None)
    return None


def headers_for(url, method, body):
    cmd = ["curl", "-s", "-D", "-", "-o", "/dev/null", "--max-time", "10", "-X", method,
           "-H", "Origin: https://freerpc.io"]
    if body is not None:
        cmd += ["-H", "content-type: application/json", "--data", body]
    out = subprocess.run(cmd + [url], capture_output=True, text=True).stdout
    h = {}
    for line in out.replace("\r", "").split("\n"):
        if line.startswith("HTTP/"):
            h = {}  # keep only the last response's headers (after redirects)
        elif ":" in line:
            k, v = line.split(":", 1)
            h[k.strip().lower()] = v.strip()
    return h


UNIT = {"s": 1, "sec": 1, "second": 1, "m": 60, "min": 60, "minute": 60, "h": 3600, "hour": 3600,
        "d": 86400, "day": 86400, "month": 2592000}
NICE = [(1, "s"), (10, "10 s"), (60, "min"), (3600, "h"), (86400, "day"), (2592000, "month")]


def window_label(seconds):
    for w, label in NICE:
        if abs(seconds - w) <= max(1, w * 0.1):
            return label
    return f"{round(seconds)} s"


def parse(h):
    """Return a list of (limit, window label) pairs, or [] if no usable limit."""
    out = []
    # IETF draft: RateLimit-Policy: 20;w=7, 1000;w=3600
    pol = h.get("ratelimit-policy") or h.get("x-ratelimit-policy")
    if pol:
        for m in re.finditer(r"(\d+)\s*;\s*w=(\d+)", pol):
            out.append((int(m.group(1)), window_label(int(m.group(2)))))
        if out:
            return out
    # Per-window headers: x-ratelimit-limit-minute: 5, ratelimit-limit-second: 7, ...
    for k, v in h.items():
        m = re.fullmatch(r"(?:x-)?ratelimit-limit-(sec|second|minute|min|hour|day|month)", k)
        if m and v.isdigit():
            pair = (int(v), window_label(UNIT[m.group(1)]))
            if pair not in out:
                out.append(pair)
    if out:
        return sorted(out, key=lambda p: [l for _, l in NICE].index(p[1]) if p[1] in [l for _, l in NICE] else 99)
    # Plain limit: only usable when this request opened a fresh window (remaining = limit - 1)
    # and the reset is given in seconds, so it equals the window length. Resets given as a
    # timestamp are skipped: those windows are usually clock-aligned, so the time left says
    # nothing about the window's length.
    lim = h.get("x-ratelimit-limit") or h.get("ratelimit-limit")
    rem = h.get("x-ratelimit-remaining") or h.get("ratelimit-remaining")
    reset = h.get("x-ratelimit-reset") or h.get("ratelimit-reset")
    if lim and rem and reset and lim.isdigit() and rem.isdigit():
        try:
            r = float(reset)
        except ValueError:
            return []
        if r < 1e9 and int(rem) == int(lim) - 1 and r > 0:
            return [(int(lim), window_label(r))]
    return []


def fmt(pairs):
    return " · ".join(f"{n:,} req / {w}" for n, w in pairs)


def measure(job):
    chain, ep = job
    p = probe(chain, ep)
    if not p or ep.get("browser") is False:
        return None
    method, path, body = p
    pairs = parse(headers_for(ep["url"].rstrip("/") + path, method, body))
    return {"text": fmt(pairs), "source": "headers"} if pairs else None


def main():
    data = json.loads(OUT.read_text())
    jobs = [(c, ep) for c in data["chains"] for ep in c["endpoints"]]
    print(f"checking {len(jobs)} endpoints…", file=sys.stderr)
    with ThreadPoolExecutor(32) as pool:
        results = list(pool.map(measure, jobs))
    found = 0
    for (c, ep), measured in zip(jobs, results):
        # An endpoint's own documented limit, then what it reports, then its provider's docs.
        own = {**DOCUMENTED[ep["url"]], "source": "docs", "checked": CHECKED} if ep["url"] in DOCUMENTED else None
        rl = own or measured or documented(ep["url"])
        if rl:
            ep["rateLimit"] = rl
            found += 1
        else:
            ep.pop("rateLimit", None)
    OUT.write_text(dump(data))
    print(f"rate limit found for {found} of {len(jobs)} endpoints", file=sys.stderr)


if __name__ == "__main__":
    main()
