# Copy pipeline (operator scripts)

These files are the v4 specialist copy scanner used against Polymarket US. They are published here so the Edge+SPLIT conflict rule (2026-11-21) is versioned next to the backtest. They are **not** run by the MCP server, and they are not a complete runnable checkout: they depend on operator-only helpers (`copy_pipeline_v3.py`, `us_events.py`, `polymarket_us`, caches under `v4_cache/` and `bt/`).

- `conflict_rule.py` — shared Edge+SPLIT helper (no network, no keys).
- `copy_pipeline_v4.py` — game-line scan. Read-only plus `orders.preview` only; it never calls create/cancel.
- `prop_scan.py` — player-prop scan with the same conflict rule. Read-only.
- `overrides.py` — re-applies `config/manual_overrides.json` (published as `data/manual_overrides.json`) every time a scanner loads the rankings: game `overrides` (force keep/watch/drop, optional `min_x` size gate), `prop_overrides`, and `special_rules`. A weekly ranking refresh can't silently undo a manual include/exclude.

2026-11-25: tier changes from the user-approved 40-60c settled-bet review. Added NFL spreads (0xBc43c8bf, darkumbreon88), CFB ML (purplegatto), CBB ML (nigiri99), and props (SlickRick123 NFL props keep, NBA points watch; 0x68234 NFL receptions watch). Dropped primm NFL ML, imjustkenisghey CFB ML+spreads (his below-40c special rule is disabled), JabJabich and Gooooooollllllllll CS2 ML, keeptheblueflagflyinghigh NBA spreads, forecastication4 NBA points. TKD44 NFL spreads stay on watch with a 1.2x size gate (his bets at 1.2x+ his median stake: 56.2% win, +13.1% ROI on 89 at 40-60c).

See [docs/STRATEGY.md](../docs/STRATEGY.md) and [docs/CONFLICT_BACKTEST.md](../docs/CONFLICT_BACKTEST.md). No secrets, account IDs, or order IDs belong in this folder.
