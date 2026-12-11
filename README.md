# FreeRPC

A static site listing free public crypto RPC endpoints, with live health checks (status, latency, block height) run from the visitor's browser.

- `rpcs.json`: the list. Add an endpoint by adding `{ "url", "provider" }` to a chain. Set `"browser": false` for endpoints that block browser (CORS) requests.
- `app.js`: loads the list, probes each endpoint, renders the tables.
- Supported chain types: `evm`, `solana`, `ton`, `bitcoin`, `cosmos`, `tron`, `near`, `aptos`, `substrate`, `sui`.

Run locally:

    python3 -m http.server 8787

Deploy: any static host (Cloudflare Pages, GitHub Pages, Netlify). No build step.
