# Conflict-rule backtest (Edge+SPLIT)

Default rule as of 2026-11-21. Full write-up of a leak-free backtest over every settled bet in the ranked-wallet pool, plus a check of our own copies since 2026-11-08. No secrets, account IDs, or order IDs.

## The rule

Ignore **drop-tier** and **off-segment** opposition (those wallets are not in a copyable keep/watch segment). **HomeRunHazard NBA spreads** are fully exempt (never skipped or flipped away; this is his special copy rule). **imjustkenisghey CFB moneylines** are exempt from SPLIT skips; if record and relative size both favor a qualifying opposite side, we still flip so we do not copy both sides of a moneyline.

Against **keep/watch** opposition in the same `league|type` segment, compare both sides on:

- **Record:** point-in-time segment **$ROI** (`seg_dollar_roi` as of the last ranking snapshot / expanding history strictly before kickoff in the backtest)
- **Size:** stake relative to that wallet's usual size (median stake; HomeRunHazard NBA spreads use his $1,718 usual size)

Then:

- Both favor the candidate → **keep**
- Both favor the opposite side → **flip** to that side if it otherwise meets the pipeline rules (price band, ≥ 0.5× usual, US market, etc.); otherwise drop
- They disagree → **SPLIT, skip**

## Method

Expanding, leak-free stats computed strictly before each game's start time, on `bets_compact.pkl` (913,810 settled bets across 958 scored wallets; 347,561 clean pre-game held-to-settlement bets; 391 wallets with ranked segments). Copy ROI is a fee-free maker fill at the wallet's own average entry (`res/entry − 1`), same definition as the sizing study. Static full-sample rankings were **not** used for the headline numbers: they introduce look-ahead bias (about +10% vs −11% on the A ≠ B slice).

## 1. Better record (A) vs bigger relative size (B)

**22,842** settled opposed clean markets where both sides had a ranked-pool bettor with ≥ 30 prior clean bets in that segment and ≥ 20 prior bets for a median stake.

| Slice | n | Side A (better $ROI) | Side B (larger size vs usual) |
|---|---:|---|---|
| All conflicts | 22,842 | 11,775-10,958 (51.8% WR), **+1.72% ± 0.74%** | 12,270-10,463 (54.0% WR), **−1.71% ± 0.65%** |
| A == B (agree) | 12,557 | 6,902-5,590 (55.3%), **+1.22% ± 0.88%** | same side, +0.43% ± 0.87% if a different wallet on that side had the larger x |
| **A ≠ B (SPLIT)** | 10,285 | 4,873-5,368 (47.6%), **+2.33% ± 1.24%** | 5,368-4,873 (52.4%), **−4.33% ± 0.96%** |
| A ≠ B, tradeable 40–85¢ | 6,577 | 51.1% WR, **+2.45% ± 1.25%** | 48.9% WR, **−4.28% ± 1.22%** |
| A ≠ B, B's x ≥ 2.0 | 7,428 | **+1.97% ± 1.49%** | **−3.64% ± 1.12%** |
| A ≠ B, B's x / A's x ≥ 2.0 | 7,004 | **+3.00% ± 1.57%** | **−4.18% ± 1.15%** |
| A ≠ B, 1v1 only | 3,463 | **+3.48%** | **−5.16%** |

Side B's raw win rate can look higher because it bets a higher average entry (54.0¢ vs 46.6¢) and overpays for oversized favorites. Inside the 40–85¢ band, A wins both win rate and ROI (about a 6.7-point ROI gap). The same direction holds if "better record" is defined by shrunk score or by flat ROI, and in every date window (before 2026-09, Sep–Oct, Nov+). Bigger relative size (≥ 2× or ≥ 5× usual) does **not** overcome a worse segment record.

**Point-in-time tier pairings, A ≠ B slice (ROI ± SE):**

| Pair | n | A | B |
|---|---:|---|---|
| keep + watch | 291 | +6.90% ± 7.46% | −5.00% ± 5.61% |
| drop + watch | 1,465 | +4.56% ± 3.63% | −4.45% ± 2.53% |
| drop + drop | 6,186 | +2.94% ± 1.57% | −4.83% ± 1.26% |
| drop + keep | 672 | −1.25% ± 4.87% | −2.79% ± 3.61% |
| watch + watch | 197 | −7.98% ± 8.41% | +3.58% ± 6.61% (noisy; 40–85¢ n=122 is −4.65% vs +4.54%) |
| keep + keep | 147 | −19.42% ± 9.04% | +11.12% ± 7.49% (noisy; 40–85¢ n=83 is −5.47% vs +2.08%) |

`keep + keep` and `watch + watch` are too small to override the overall result.

## 2. Pipeline counterfactual (~$10 copy per candidate)

Applying v4 pick rules point-in-time (`keep` / `watch` plus the two specials, stake ≥ $100, x ≥ 0.5, 40–85¢ or ken CFB ML below 40¢, no totals) surfaces **7,471** historical candidates.

| Policy | n | W-L | ROI | $ on $10 copies |
|---|---:|---|---|---:|
| Take every surfaced candidate (ignore conflicts) | 7,471 | 4,187-3,231 (56.4%) | +3.39% ± 1.08% | +$2,531 |
| Non-conflicted (no keep/watch on the other side) | 5,616 | 3,157-2,411 (56.7%) | +3.63% ± 1.25% | +$2,036 |
| Conflicted vs keep/watch, all | 1,855 | 1,030-820 (55.7%) | +2.67% ± 2.19% | +$495 |
| ↳ SPLIT, would skip | 835 | 463-369 (55.6%) | +2.50% ± 3.26% | +$208 |
| ↳ Opposite edge, would skip | 393 | 212-181 (53.9%) | +1.05% ± 4.86% | +$41 |
| ↳ Candidate edge, would keep | 627 | 355-270 (56.8%) | +3.91% ± 3.74% | +$245 |
| Strict skip of *any* ranked-segment conflict (including drop) | 1,948 | — | +3.05% | +$594 (throws away most of the dollar profit; ~71% less volume than taking every candidate) |

On **standard keep + watch only** (excluding the two specials, which already have a large edge even when conflicted: specials +11.74% overall, +12.52% when conflicted, n=218):

| Policy | n | ROI | $ on $10 copies |
|---|---:|---|---:|
| Baseline, ignore conflicts | 6,731 | +2.47% | +$1,662 |
| Non-conflicted vs keep/watch | 5,094 | +2.83% | +$1,441 |
| Edge+SPLIT vs keep/watch (keep `edge_cand`, skip SPLIT and opposite-edge) | 5,644 | **+2.88%** | **+$1,628** (98% of baseline dollar profit, 16% less volume) |
| Keep-tier non-conflicted | 1,749 | +5.51% | +$964 |
| Keep-tier SPLIT | 388 | **−1.43%** | −$55 |
| Watch-tier opposite-edge | 208 | **−8.11%** | −$169 |

Flipping to the opposite side when it also qualified as a pipeline pick (n=298) went 156-142, **+3.98% ROI**, +$119.

**Strict-skip of every drop-tier conflict hurts** (cuts ~71% of volume). **Edge+SPLIT vs keep/watch opposition helps pick quality**, especially on ordinary keep and watch bets, while almost fully preserving dollar profit.

## 3. Our copies since 2026-11-08

From `activities_record.json`, excluding `off_record.json` (and excluding one unattributed Ravens moneyline). 80 settled copy bets: **45-35, +$61.88**.

Using the ranking snapshot that was live on each bet's date (Nov 8 / 12 / 16):

- **16 copies had an at-the-time keep/watch conflict: 9-7, +$23.65** (on $152.35, +15.52% ROI). Of those, the five SPLIT cases excluding one HomeRunHazard special went **1-3 (−$16.98)**.
- **64 had no at-the-time keep/watch conflict: 36-28, +$38.23** (on $606.03, +6.31% ROI).

This live sample is small. The historical pool above is the one that justifies the default.

## Verdict

**Better segment record/ROI wins**; bigger-than-usual size does not. Skipping every conflict, including drop-tier opposition, throws away volume and profit. The default is **Edge+SPLIT against keep/watch opposition only**, with the two specials exempt as specified above.
