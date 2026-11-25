"""Edge+SPLIT conflict rule (default as of 2026-11-21).

Ignore drop-tier and off-segment opposition. HomeRunHazard NBA spreads are
fully exempt (never skipped or flipped away). imjustkenisghey CFB moneylines
are exempt from SPLIT skips; if record and size both favor a qualifying
opposite side, the pipeline still flips so we do not copy both sides of a
moneyline. The comparison is always reported.

Against keep/watch opposition in the same segment:
  record  = higher point-in-time segment $ROI (seg_dollar_roi, else flat ROI)
  size    = larger stake relative to that wallet's usual size
  both favor the candidate  -> keep (edge_cand)
  both favor the opposite   -> flip if that side otherwise meets the pipeline
                               rules (price band, size, US market, etc.);
                               otherwise drop (edge_opp_drop)
  they disagree             -> skip (split)
"""
HRH_W = "0x5268527977f700f9bf9b6d5cd843859e4e70135d"
KEN_W = "0xe963d57ab09233f3cb2bf1546660a1b4638e6753"
RANKED = frozenset({"keep", "watch"})

def _wallet(h):
    return (h.get("wallet") or h.get("w") or "").lower()

def _seg(h):
    return h.get("segment") or h.get("seg") or ""

def _name(h):
    return h.get("name") or (h.get("a") or {}).get("name") or _wallet(h)[:12]

def _tier(h):
    return h.get("tier") or h.get("status") or (h.get("a") or {}).get("status") or "unranked"

def _ken_rule_active():
    """imjustkenisghey's CFB ML exemption only while his special rule is active in config (disabled 2026-11-25)."""
    try:
        import json, os
        O = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "manual_overrides.json")))
        return any(r.get("wallet", "").lower() == KEN_W for r in O.get("special_rules", []))
    except Exception:
        return False

def is_exempt_holder(h):
    w, seg = _wallet(h), (_seg(h) or "").lower()
    if w == HRH_W and seg == "nba|spread": return True
    if w == KEN_W and seg == "cfb|moneyline" and _ken_rule_active(): return True
    return False

def is_exempt_side(holders):
    return any(is_exempt_holder(h) for h in (holders or []))

def ranked_same_seg(holders, seg):
    """keep/watch holders in this exact segment (drop and off-segment ignored)."""
    seg = (seg or "").lower()
    out = []
    for h in holders or []:
        if _tier(h) not in RANKED: continue
        hs = (_seg(h) or "").lower()
        if seg and hs and hs != seg: continue
        out.append(h)
    return out

def droi(h):
    a = h.get("a") or {}
    for src in (h, a):
        for k in ("dollar_roi", "seg_dollar_roi", "droi"):
            if src.get(k) is not None: return src[k]
    for src in (h, a):
        for k in ("flat_roi", "seg_flat_roi"):
            if src.get(k) is not None: return src[k]
    return None

def x_of(h):
    if h.get("x_median") is not None: return h["x_median"]
    if h.get("x") is not None: return h["x"]
    a = h.get("a") or {}
    if h.get("stake") and (a.get("median_stake") or h.get("median_stake")):
        med = a.get("median_stake") or h.get("median_stake")
        if med: return h["stake"] / med
    return None

def n_of(h):
    a = h.get("a") or {}
    return h.get("seg_bets") or h.get("n") or h.get("seg_n") or a.get("seg_bets") or a.get("n") or 0

def best_record(holders):
    return max(holders, key=lambda h: ((droi(h) if droi(h) is not None else -999), n_of(h)))

def best_size(holders):
    return max(holders, key=lambda h: (x_of(h) if x_of(h) is not None else -1))

def fmt_side(h):
    d, x, n = droi(h), x_of(h), n_of(h)
    roi = "n/a" if d is None else f"{d*100:+.1f}%"
    xs = "?" if x is None else f"{x:.2f}x"
    nn = f"n={n}" if n else "n=?"
    return f"{_name(h)[:20]} [{_tier(h)}] {_seg(h)} {nn} $ROI {roi} {xs}"

def decide(cand_holders, opp_holders):
    """Compare a candidate side to keep/watch opposition. Does not apply exemptions."""
    if not cand_holders:
        return dict(decision="no_candidate", rec_side=None, size_side=None,
                    line="no candidate holders")
    if not opp_holders:
        return dict(decision="no_ranked_opp", rec_side=None, size_side=None,
                    line="no keep/watch opposition in this segment (drop/off-segment ignored)")
    c_rec, o_rec = best_record(cand_holders), best_record(opp_holders)
    c_sz, o_sz = best_size(cand_holders), best_size(opp_holders)
    cd, od = droi(c_rec), droi(o_rec)
    cx, ox = x_of(c_sz), x_of(o_sz)
    if cd is None or od is None or cx is None or ox is None:
        return dict(decision="unscored", rec_side=None, size_side=None,
                    cand_rec=c_rec, opp_rec=o_rec, cand_sz=c_sz, opp_sz=o_sz,
                    line=f"unscored conflict (missing $ROI or size): cand {fmt_side(c_rec)} vs opp {fmt_side(o_rec)}")
    rec_side = "cand" if cd > od else ("opp" if od > cd else "tie")
    size_side = "cand" if cx > ox else ("opp" if ox > cx else "tie")
    # A tie on one axis is not agreement: only both strictly cand -> keep,
    # both strictly opp -> flip; anything else (incl. ties) is SPLIT.
    if rec_side == "cand" and size_side == "cand":
        decision = "edge_cand"
    elif rec_side == "opp" and size_side == "opp":
        decision = "edge_opp"
    else:
        decision = "split"
    line = (f"record -> {rec_side}: {fmt_side(c_rec)} vs {fmt_side(o_rec)}; "
            f"size -> {size_side}: {fmt_side(c_sz)} vs {fmt_side(o_sz)}")
    return dict(decision=decision, rec_side=rec_side, size_side=size_side,
                cand_rec=c_rec, opp_rec=o_rec, cand_sz=c_sz, opp_sz=o_sz, line=line)

def decision_label(d, exempt=False):
    if exempt and d.get("decision") in ("split", "edge_opp", "unscored"):
        return f"EXEMPT (special rule kept) despite {d['decision']}"
    return {"edge_cand": "KEEP (record and size favor this side)",
            "edge_opp": "FLIP (record and size favor the opposite side)",
            "split": "SPLIT skip (record and size disagree)",
            "no_ranked_opp": "no keep/watch opposition",
            "unscored": "unscored opposition (kept)",
            "no_candidate": "no candidate"}.get(d.get("decision"), d.get("decision"))
