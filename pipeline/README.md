# Copy pipeline (operator scripts)

These files are the v4 specialist copy scanner used against Polymarket US. They are published here so the Edge+SPLIT conflict rule (2026-11-21) is versioned next to the backtest. They are **not** run by the MCP server, and they are not a complete runnable checkout: they depend on operator-only helpers (`copy_pipeline_v3.py`, `us_events.py`, `polymarket_us`, caches under `v4_cache/` and `bt/`).

- `conflict_rule.py` — shared Edge+SPLIT helper (no network, no keys).
- `copy_pipeline_v4.py` — game-line scan. Read-only plus `orders.preview` only; it never calls create/cancel.
- `prop_scan.py` — player-prop scan with the same conflict rule. Read-only.

See [docs/STRATEGY.md](../docs/STRATEGY.md) and [docs/CONFLICT_BACKTEST.md](../docs/CONFLICT_BACKTEST.md). No secrets, account IDs, or order IDs belong in this folder.
