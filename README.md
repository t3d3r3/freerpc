# FreeRPC

A static site listing free public crypto RPC endpoints, with live health checks (status, latency, block height) run from the visitor's browser.

- `rpcs.json`: the list. Add an endpoint by adding `{ "url", "provider" }` to a chain. Set `"browser": false` for endpoints that block browser (CORS) requests.
- `app.js`: loads the list, renders it 20 chains per page, and probes only the endpoints on the page being viewed.
- `scripts/import_chains.py`: appends chains missing from `rpcs.json`, taken from [chainlist.org](https://chainlist.org) (EVM) the [Mintscan registry](https://github.com/CosmosLabsKR/chainlist) (Cosmos, REST endpoints marked `"api": "rest"`) and [Subscan's network list](https://www.subscan.io/network_list) (Substrate; RPCs from Polkadot.js Apps, kept only if they answer over HTTP). Existing endpoints are never changed. It also sets each chain's `tvl` (USD, from [DefiLlama](https://defillama.com)) and sorts the list by it, largest first; the site shows chains in file order. Run `python3 scripts/import_chains.py` to refresh.
- `scripts/rate_limits.py`: sends every endpoint one health-check request and stores the rate limit it reports in its `RateLimit` response headers as `"rateLimit": {"text", "source": "headers"}`. Limits from providers' own docs, for single endpoints or whole providers matched by hostname, are listed in the script with a link (`"source": "docs"`). Endpoints with neither show "not published" on the site. Run it after `import_chains.py`.
- Supported chain types: `evm`, `solana`, `ton`, `bitcoin`, `cosmos`, `tron`, `near`, `aptos`, `substrate`, `sui`.

Run locally:

    python3 -m http.server 8787

Deploy: any static host (Cloudflare Pages, GitHub Pages, Netlify). No build step.
