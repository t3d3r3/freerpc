#!/usr/bin/env python3
"""Add chains missing from rpcs.json, taken from public registries:

  - chainlist.org (EVM chains and their public RPCs): https://chainlist.org/rpcs.json
  - Mintscan chain registry (Cosmos chains and their REST/LCD endpoints):
    https://github.com/CosmosLabsKR/chainlist
  - Subscan's network list (Substrate chains): https://www.subscan.io/network_list
    Subscan's API is encrypted, so its mainnets are listed in SUBSCAN below. Their RPCs
    come from the Polkadot.js Apps endpoint list (wss:// turned into https://), and only
    endpoints that answer chain_getHeader over HTTP are kept.

Existing entries keep their endpoints; only missing chains are added. Every chain then
gets a "tvl" (USD, from DefiLlama, falling back to chainlist.org) and the whole list is
sorted by it, largest first. Run from the repo root:  python3 scripts/import_chains.py
"""
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "rpcs.json"
CHAINLIST = "https://chainlist.org/rpcs.json"
MINTSCAN = "https://raw.githubusercontent.com/CosmosLabsKR/chainlist/main/chain"
LLAMA = "https://api.llama.fi/v2/chains"
TESTNET_WORDS = re.compile(r"\b(testnet|devnet|sepolia|goerli|holesky|hoodi)\b", re.I)
# Mintscan api_name -> id already used in rpcs.json
COSMOS_ALIASES = {"cosmos": "cosmoshub"}

PJS = "https://raw.githubusercontent.com/polkadot-js/apps/master/packages/apps-config/src/endpoints"
PJS_FILES = {"polkadot": "productionRelayPolkadot", "kusama": "productionRelayKusama", "solo": "production"}
# Subscan mainnets (subdomain, name, symbol) -> (Polkadot.js file, info key), or None
# when Polkadot.js doesn't list it and only the extra endpoints below are used.
# Midnight is left out: no public HTTP RPC as of 2026-12.
SUBSCAN = [
    ("kusama", "Kusama", "KSM", ("kusama", "kusama")),
    ("assethub-polkadot", "AssetHub Polkadot", "DOT", ("polkadot", "PolkadotAssetHub")),
    ("assethub-kusama", "AssetHub Kusama", "KSM", ("kusama", "KusamaAssetHub")),
    ("bridgehub-polkadot", "BridgeHub Polkadot", "DOT", ("polkadot", "polkadotBridgeHub")),
    ("bridgehub-kusama", "BridgeHub Kusama", "KSM", ("kusama", "kusamaBridgeHub")),
    ("collectives-polkadot", "Collectives Polkadot", "DOT", ("polkadot", "polkadotCollectives")),
    ("coretime-polkadot", "Coretime Polkadot", "DOT", ("polkadot", "polkadotCoretime")),
    ("coretime-kusama", "Coretime Kusama", "KSM", ("kusama", "kusamaCoretime")),
    ("people-polkadot", "People Polkadot", "DOT", ("polkadot", "polkadotPeople")),
    ("people-kusama", "People Kusama", "KSM", ("kusama", "kusamaPeople")),
    ("altair", "Altair", "AIR", ("kusama", "altair")),
    ("astar", "Astar", "ASTR", ("polkadot", "astar")),
    ("shiden", "Shiden", "SDN", ("kusama", "shiden")),
    ("autonomys", "Autonomys", "AI3", ("solo", "autonomys-mainnet")),
    ("avail", "Avail", "AVAIL", None),
    ("bifrost", "Bifrost", "BNC", ("polkadot", "bifrost")),
    ("centrifuge", "Centrifuge", "CFG", ("polkadot", "centrifuge")),
    ("creditcoin", "Creditcoin", "CTC", ("solo", "creditcoin")),
    ("crust", "Crust", "CRU", ("solo", "crust")),
    ("crust-parachain", "Crust Parachain", "CRU", ("polkadot", "crustParachain")),
    ("darwinia", "Darwinia", "RING", ("polkadot", "darwinia")),
    ("energywebx", "Energy Web X", "EWT", ("polkadot", "ewx")),
    ("enjin", "Enjin Relay", "ENJ", None),
    ("matrix", "Enjin Matrix", "ENJ", None),
    ("canary", "Canary Relay", "cENJ", None),
    ("canary-matrix", "Canary Matrix", "cENJ", None),
    ("humanode", "Humanode", "HMND", ("solo", "humanode")),
    ("moonbeam", "Moonbeam", "GLMR", ("polkadot", "moonbeam")),
    ("moonriver", "Moonriver", "MOVR", ("kusama", "moonriver")),
    ("mythos", "Mythos", "MYTH", ("polkadot", "mythos")),
    ("peaq", "Peaq", "PEAQ", None),
    ("polymesh", "Polymesh", "POLYX", ("solo", "polymesh")),
    ("sxt", "Space and Time", "SXT", None),
    ("vara", "Vara", "VARA", ("solo", "vara")),
    ("vflow", "VFlow", "VFY", ("solo", "VFlow")),
    ("zkverify", "zkVerify", "VFY", ("solo", "zkVerify")),
]
SUBSTRATE_EXTRA = {
    "avail": [("Avail (official)", "https://mainnet.avail-rpc.com"), ("OnFinality", "https://avail.api.onfinality.io/public")],
    "enjin": [("Enjin (official)", "https://rpc.relay.blockchain.enjin.io")],
    "matrix": [("Enjin (official)", "https://rpc.matrix.blockchain.enjin.io")],
    "canary": [("Enjin (official)", "https://rpc.relay.canary.enjin.io")],
    "canary-matrix": [("Enjin (official)", "https://rpc.matrix.canary.enjin.io")],
    "peaq": [("OnFinality", "https://peaq.api.onfinality.io/public"), ("Allnodes", "https://peaq-rpc.publicnode.com")],
    "sxt": [("Space and Time (official)", "https://rpc.mainnet.sxt.network")],
}


def get_json(url):
    # curl uses the system certificate store (python.org builds of Python often have none).
    out = subprocess.run(["curl", "-fsSL", "--max-time", "60", "-A", "freerpc-import", url],
                         check=True, capture_output=True).stdout
    return json.loads(out)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-") or "chain"


def provider_from(url):
    host = urlparse(url).hostname or url
    host = re.sub(r"^(www|rpc|api|rest|lcd|mainnet)\.", "", host)
    return host


def usable(url):
    return isinstance(url, str) and url.startswith("https://") and "${" not in url and " " not in url


def norm(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def evm_chains(chainlist, known_ids):
    out = []
    for c in chainlist:
        cid = c.get("chainId")
        name = c.get("name") or ""
        if c.get("isTestnet") or TESTNET_WORDS.search(name) or cid in known_ids or not isinstance(cid, int):
            continue
        seen, eps = set(), []
        for r in c.get("rpc", []):
            url = (r.get("url") if isinstance(r, dict) else r or "").rstrip("/")
            if usable(url) and url not in seen:
                seen.add(url)
                eps.append({"url": url, "provider": provider_from(url)})
        if not eps:
            continue
        known_ids.add(cid)
        cur = c.get("nativeCurrency") or {}
        explorers = [e["url"] for e in c.get("explorers") or [] if usable(e.get("url"))]
        chain = {
            "id": slug(c.get("chainSlug") or c.get("shortName") or name),
            "name": name,
            "type": "evm",
            "chainId": cid,
            "symbol": cur.get("symbol") or "ETH",
        }
        if cur.get("decimals") not in (None, 18):
            chain["decimals"] = cur["decimals"]
        if explorers:
            chain["explorer"] = explorers[0].rstrip("/")
        chain["endpoints"] = eps
        out.append(chain)
    return out


def cosmos_param(name):
    for f in ("param_2.json", "param.json"):
        try:
            return get_json(f"{MINTSCAN}/{name}/{f}")
        except Exception:
            pass
    return None


def cosmos_chains(known, known_chain_ids):
    names = [n for n in get_json(f"{MINTSCAN}/active-cosmos-chains.json")
             if slug(COSMOS_ALIASES.get(n, n)) not in known]
    with ThreadPoolExecutor(16) as pool:
        params = list(pool.map(cosmos_param, names))
    out = []
    for name, p in zip(names, params):
        if not p:
            print(f"  skip {name}: no params", file=sys.stderr)
            continue
        seen, eps = set(), []
        for e in p.get("lcd_endpoint") or []:
            url = (e.get("url") or "").rstrip("/")
            if usable(url) and url not in seen:
                seen.add(url)
                eps.append({"url": url, "provider": e.get("provider") or provider_from(url), "api": "rest"})
        if not eps or p.get("chain_id_cosmos") in known_chain_ids:
            continue
        chain = {
            "id": slug(p.get("api_name") or name),
            "name": p.get("chain_name") or name,
            "type": "cosmos",
            "chainId": p.get("chain_id_cosmos"),
            "symbol": p.get("staking_asset_symbol") or "",
        }
        ex = (p.get("explorer") or {}).get("url")
        if usable(ex):
            chain["explorer"] = ex.rstrip("/")
        chain["endpoints"] = eps
        out.append(chain)
    return out


def get_text(url):
    return subprocess.run(["curl", "-fsSL", "--max-time", "60", url], check=True, capture_output=True,
                          text=True).stdout


def pjs_entries(src):
    """Pull {info: [(provider, url)]} out of a Polkadot.js endpoints .ts file (first entry wins)."""
    out = {}
    for m in re.finditer(r"\binfo:\s*'([^']+)'", src):
        nxt = src.find("info:", m.end())
        seg = src[m.start(): nxt if nxt != -1 else len(src)]
        pm = re.search(r"providers:\s*\{(.*?)\n\s*\}", seg, re.S)
        provs = []
        for line in (pm.group(1).splitlines() if pm else []):
            line = line.strip()
            lm = None if line.startswith("//") else re.match(r"""['"]?([^'":]+?)['"]?\s*:\s*'([^']+)'""", line)
            if lm and lm.group(2).startswith(("wss://", "ws://")):
                url = re.sub(r"^ws", "http", lm.group(2))
                url = re.sub(r"(onfinality\.io/public)-ws$", r"\1", url).rstrip("/")
                provs.append((lm.group(1).strip(), url))
        if provs:
            out.setdefault(m.group(1), provs)
    return out


def substrate_alive(url):
    body = '{"jsonrpc":"2.0","id":1,"method":"chain_getHeader","params":[]}'
    r = subprocess.run(["curl", "-s", "--max-time", "10", "-X", "POST", "-H", "content-type: application/json",
                        "--data", body, url], capture_output=True, text=True)
    try:
        return int(json.loads(r.stdout)["result"]["number"], 16) > 0
    except Exception:
        return False


def substrate_chains(ids, substrate_ids):
    pjs = {k: pjs_entries(get_text(f"{PJS}/{f}.ts")) for k, f in PJS_FILES.items()}
    todo = []
    for host, name, symbol, ref in SUBSCAN:
        if host in substrate_ids or f"{host}-substrate" in substrate_ids:
            continue
        provs = list(pjs[ref[0]].get(ref[1], [])) if ref else []
        provs += SUBSTRATE_EXTRA.get(host, [])
        todo.append((host, name, symbol, list(dict.fromkeys(provs))))
    urls = sorted({u for *_, provs in todo for _, u in provs})
    with ThreadPoolExecutor(16) as pool:
        alive = dict(zip(urls, pool.map(substrate_alive, urls)))
    out = []
    for host, name, symbol, provs in todo:
        eps = [{"url": u, "provider": p} for p, u in provs if alive[u]]
        if not eps:
            print(f"  skip {host}: no endpoint answered over HTTP", file=sys.stderr)
            continue
        out.append({
            # EVM entries for Moonbeam, Astar etc. already use the plain name.
            "id": f"{host}-substrate" if host in ids else host,
            "name": name, "type": "substrate", "symbol": symbol,
            "explorer": f"https://{host}.subscan.io", "endpoints": eps,
        })
    return out


def dump(data):
    # One chain per line keeps the file readable and the diffs small.
    lines = ",\n".join(
        "    " + json.dumps({k: v for k, v in c.items() if k != "endpoints"} | {"endpoints": c["endpoints"]},
                           ensure_ascii=False)
        for c in data["chains"])
    return f'{{\n  "updated": "{data["updated"]}",\n  "chains": [\n{lines}\n  ]\n}}\n'


def main():
    data = json.loads(OUT.read_text())
    chains = data["chains"]
    ids = {c["id"] for c in chains}
    evm_ids = {c["chainId"] for c in chains if c["type"] == "evm"}

    print("fetching chainlist.org…", file=sys.stderr)
    chainlist = get_json(CHAINLIST)
    evm = evm_chains(chainlist, evm_ids)
    print("fetching Mintscan registry…", file=sys.stderr)
    cosmos = cosmos_chains(ids, {c.get("chainId") for c in chains if c["type"] == "cosmos"})
    print("fetching Polkadot.js endpoints and testing them…", file=sys.stderr)
    substrate = substrate_chains(ids, {c["id"] for c in chains if c["type"] == "substrate"})
    print("fetching DefiLlama TVL…", file=sys.stderr)
    llama = get_json(LLAMA)

    new = evm + cosmos + substrate
    for c in new:
        base, n = c["id"], 2
        while c["id"] in ids:
            c["id"] = f"{base}-{n}"
            n += 1
        ids.add(c["id"])
    chains.extend(new)

    # TVL: DefiLlama by EVM chain ID, then chainlist.org by chain ID, then DefiLlama by name.
    llama_id = {x["chainId"]: x["tvl"] for x in llama if isinstance(x.get("chainId"), int)}
    llama_name = {norm(x["name"]): x["tvl"] for x in llama}
    chainlist_id = {x["chainId"]: x["tvl"] for x in chainlist if x.get("tvl")}
    for c in chains:
        cid = c.get("chainId") if c["type"] == "evm" else None
        tvl = llama_id.get(cid) or chainlist_id.get(cid) or llama_name.get(norm(c["name"])) or 0
        c["tvl"] = round(tvl)
    chains.sort(key=lambda c: -c["tvl"])  # stable: chains without TVL keep their order
    data["updated"] = date.today().isoformat()
    OUT.write_text(dump(data))
    eps = sum(len(c["endpoints"]) for c in new)
    print(f"{sum(1 for c in chains if c['tvl'])} chains have TVL", file=sys.stderr)
    print(f"added {len(new)} chains ({len(evm)} EVM, {len(cosmos)} Cosmos, {len(substrate)} Substrate), "
          f"{eps} endpoints; "
          f"total {len(chains)} chains", file=sys.stderr)


if __name__ == "__main__":
    main()
