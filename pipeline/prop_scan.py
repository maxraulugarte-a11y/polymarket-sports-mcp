"""Player-prop copy scanner (2026-11-20). READ-ONLY: market data + public positions only; never creates/cancels orders.
Reads  v4_cache/prop_rankings.json (bt/props/analyze_v2.py). Copies only keep/watch prop segments:
  (wallet, league, prop_type) if that row has n>=30, else fallback (wallet, league, ALL).
For each such wallet's OPEN player-prop positions (game today or later, stake >= max($25, 0.5x their median prop stake)):
  * maps the global ladder market (e.g. nfl-pit-cin-2026-11-15-rec-jamarr-chase-7pt5, Over/Under) to the Polymarket US
    yes/no ladder rung astatc-<event>-<stat>-<player>-gte<ceil(line)> (Over/Yes = BUY_LONG, Under/No = BUY_SHORT);
    a missing rung is reported, never substituted;
  * flags two-sided holders and conflicting tracked holders;
  * applies the same Edge+SPLIT conflict rule as copy_pipeline_v4 (ignore drop/untracked opposition;
    against keep/watch on the other side of the same rung, keep if record and relative size agree
    on this side, flip if they agree on the other side and that side otherwise qualifies, else SPLIT skip);
  * proposes a fee-free resting price = min(source wallet's own entry, US ask - 1c) floored to tick, GTD 5 min before kickoff;
    skips when the ask is more than execution.max_drift_c (3c) above that wallet's entry (2026-12-01);
  * 2026-12-01: config blocked_leagues (esports) skipped; generic (non-override) watch rows must pass form_gate.py;
    every candidate carries source_wallet/source_name/source_segment/source_x_median/source_entry; stake = config
    default_prop_stake_usd ($10) unless --stake or a prop_overrides stake_usd.
Prices: 40-60c preferred (flag 'outside 40-60c' otherwise); entries outside 30-85c are skipped.
Usage: python prop_scan.py [--stake 10] [--leagues nfl,nba,...]   -> v4_cache/prop_candidates.json"""
import os,sys,re,json,math,time,collections,datetime as dt,unicodedata
sys.path.insert(0,os.path.join(os.path.dirname(os.path.abspath(__file__)),"bt"))
from netutil import get
from us_events import resolve_us_event
import conflict_rule as cr
os.chdir(os.path.dirname(os.path.abspath(__file__)))
D="https://data-api.polymarket.com/v2"; PT=dt.timezone(dt.timedelta(hours=-8))
STAKE=float(sys.argv[sys.argv.index("--stake")+1]) if "--stake" in sys.argv else 10.0
LEAGUES=set(sys.argv[sys.argv.index("--leagues")+1].split(",")) if "--leagues" in sys.argv else None
PX_MIN,PX_MAX,PREF_LO,PREF_HI,MIN_POS,GTD_LEAD_MIN=0.30,0.85,0.40,0.60,25.0,5
SOCCER_LG={"epl","lal","sea","bun","fl1","ucl","uel","mls","bra","mex","elc","fifwc","unl","uwcl"}
# global prop type (analyze_v2.ptype) -> US sportsMarketType (note: US has NO hockey_player_shots, soccer shots/assists)
USTYPE={
  "rec_yds":"football_player_receiving_yards","receptions":"football_player_receptions","rush_yds":"football_player_rushing_yards",
  "pass_yds":"football_player_passing_yards","anytime_td":"football_player_touchdowns","2plus_td":"football_player_touchdowns",
  "pass_td":"football_player_passing_touchdowns","pass_comp":"football_player_passing_completions",
  "passing_attempts":"football_player_passing_attempts","rush_att":"football_player_rushing_attempts",
  "first_td":"football_player_first_touchdown","scrimmage_yards":"football_player_scrimmage_yards",
  "longest_rec":"football_player_longest_reception","interceptions":"football_player_interceptions_thrown",
  "fantasy_points":"football_player_fantasy_points_ppr",
  "points":"basketball_player_points","rebounds":"basketball_player_rebounds","assists":"basketball_player_assists",
  "threes":"basketball_player_threes","steals":"basketball_player_steals","blocks":"basketball_player_blocks",
  "pra":"basketball_player_points_rebounds_assists","double_double":"basketball_player_double_double",
  "triple_double":"basketball_player_triple_double",
  "anytime_goalscorer":"soccer_player_goals",
}
def us_market_type(lg,pt):
    if lg=="nhl":
        return {"goals":"hockey_player_goals","points":"hockey_player_points","assists":"hockey_player_assists"}.get(pt)
    if lg in SOCCER_LG and pt in ("goals","anytime_goalscorer"):
        return "soccer_player_goals"
    if lg in SOCCER_LG and pt in ("assists","shots","shots_on_target"):
        return None
    return USTYPE.get(pt)
PROPSLUG=re.compile(r"^([a-z0-9]+)-([a-z0-9]+)-([a-z0-9]+)-(\d{4}-\d\d-\d\d)-(.+)$")
def _pt(t):
    t=t.split(":",1)[1].strip() if ":" in t else t
    t=re.sub(r"\s*O/U\s*[\d.]+$","",t).strip()
    m={"Receiving Yards":"rec_yds","Receptions":"receptions","Rushing Yards":"rush_yds","Passing Yards":"pass_yds","Anytime Touchdown":"anytime_td",
       "Points":"points","Rebounds":"rebounds","Assists":"assists","3-Pointers Made":"threes","Home Runs":"home_runs","Strikeouts":"strikeouts",
       "Total Bases":"total_bases","Hits":"hits","Passing Touchdowns":"pass_td","First Touchdown":"first_td","2+ Touchdowns":"2plus_td",
       "Passing Completions":"pass_comp","Steals":"steals","Blocks":"blocks","Hits + Runs + RBIs":"h_r_rbi","Outs Recorded":"outs",
       "Points + Rebounds + Assists":"pra","Pts + Reb + Ast":"pra","Rushing Attempts":"rush_att","Passing Attempts":"passing_attempts",
       "Scrimmage Yards":"scrimmage_yards","Longest Reception":"longest_rec","Interceptions Thrown":"interceptions","Interceptions":"interceptions",
       "Fantasy Points":"fantasy_points","Double Double":"double_double","Double-Double":"double_double",
       "Triple Double":"triple_double","Triple-Double":"triple_double",
       "Shots on Goal":"shots_on_goal","Saves":"saves","Goals":"goals","Anytime Goalscorer":"anytime_goalscorer",
       "Shots":"shots","Shots on Target":"shots_on_target"}
    if t in m: return m[t]
    t2=re.sub(r"^\d+\+\s*","",t).strip().lower()
    return {"goals":"goals","assists":"assists","shots":"shots","shots on target":"shots_on_target","saves":"saves",
            "shots on goal":"shots_on_goal","points":"points","rebounds":"rebounds","threes":"threes",
            "touchdowns":"anytime_td","tackles":"tackles"}.get(t2,t2.replace(" ","_")[:20])
norm=lambda s:re.sub(r"[^a-z]","",unicodedata.normalize("NFKD",s or "").encode("ascii","ignore").decode().lower())
def line_of(slug,title):
    m=re.search(r"-(\d+)pt(\d+)$",slug or "")
    if m: return float(f"{m.group(1)}.{m.group(2)}")
    m=re.search(r"O/U\s*([\d.]+)",title or "")
    if m: return float(m.group(1))
    m=re.search(r":\s*(\d+)\+",title or "")
    if m: return int(m.group(1))-0.5
    return None
def main():
    from polymarket_us import PolymarketUS
    R=json.load(open("v4_cache/prop_rankings.json"))
    import overrides; overrides.apply_props(R)   # config/manual_overrides.json prop_overrides (refresh-proof)
    import form_gate as FG
    global STAKE
    CFG=overrides.load_cfg(); BLOCK=overrides.blocked(CFG); EXE=overrides.execution(CFG)
    if "--stake" not in sys.argv and CFG.get("default_prop_stake_usd"): STAKE=float(CFG["default_prop_stake_usd"])
    MAXDRIFT=float(EXE["max_drift_c"])/100; UNDER=float(EXE["rest_under_ask_c"])/100
    FS=FG.settings(CFG); PF=FG.prop_form(CFG) if FS.get("enabled",True) else {}; gated=set()
    def form_ok(r):
        """2026-12-01: generic (non-override) watch prop rows must pass the own-form gate (config generic_watch_form)."""
        if not FS.get("enabled",True) or not overrides.is_generic_watch(r): return True
        ok=FG.passes(PF.get((r["wallet"],r["league"],r["prop_type"])),FS)
        if not ok: gated.add((r["name"],r["league"],r["prop_type"]))
        return ok
    print(f"blocked leagues {sorted(BLOCK)}; prop stake ${STAKE:.2f}; rest at min(wallet entry, ask-{UNDER*100:.0f}c), skip if ask > wallet entry +{MAXDRIFT*100:.0f}c",flush=True)
    seg={(r["wallet"],r["league"],r["prop_type"]):r for r in R["rows"]}
    wallets=sorted({r["wallet"] for r in R["rows"] if r["status"] in ("keep","watch")})
    def tier(w,lg,pt):
        r=seg.get((w,lg,pt))
        if r and r["n"]>=30: return r
        return seg.get((w,lg,"ALL"))
    c=PolymarketUS(key_id=os.environ["POLYMARKET_KEY_ID"],secret_key=os.environ["POLYMARKET_SECRET_KEY"])
    EVC={}
    def usev(e):
        if e not in EVC:
            try: EVC[e]=c.events.retrieve_by_slug(e)["event"]
            except Exception: EVC[e]=None
        return EVC[e]
    today=(dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=12)).date().isoformat()
    votes=collections.defaultdict(list); holders=collections.defaultdict(list); mine=collections.defaultdict(set)
    for w in wallets:
        pos=[]; cur=None
        while True:
            q=dict(user=w,status="OPEN",limit=500)
            if cur: q["cursor"]=cur
            d=get(f"{D}/positions",q)
            if d is None or "_error" in d: print("positions fetch failed",R["wallets"].get(w,{}).get("name",w[:10])); break
            pos+=d.get("data",[]); cur=(d.get("pagination") or {}).get("next_cursor")
            if not cur or len(pos)>=5000: break
        for p in pos:
            sl=p.get("slug") or ""; m=PROPSLUG.match(sl); t=p.get("title") or ""
            if not m or ":" not in t or m.group(4)<today: continue
            if not ("player-props" in (p.get("event_slug") or "") or "O/U" in t or "Anytime" in t or "Goalscorer" in t or "Touchdown" in t or "Double" in t or re.search(r":\s*\d+\+",t)): continue
            if " vs" in t.split(":")[0] or "-total-" in sl or "-spread-" in sl: continue   # game lines, not player props
            lg=m.group(1)
            if LEAGUES and lg not in LEAGUES: continue
            if lg.lower() in BLOCK: continue   # esports etc. (config blocked_leagues)
            pt=_pt(t); r=tier(w,lg,pt)
            stake=(p.get("avg_price") or 0)*(p.get("current_size") or 0)
            holders[p.get("token_id")].append(dict(w=w,name=R["wallets"].get(w,{}).get("name",w[:10]),stake=round(stake),status=(r or {}).get("status","untracked")))
            mine[(w,p.get("condition_id"))].add(p.get("token_id"))
            if not r or r["status"] not in ("keep","watch") or not (0.02<(p.get("current_price") or 0)<0.98): continue
            if not form_ok(r): continue
            med=r.get("median_stake") or 0
            if stake<max(MIN_POS,0.5*med): continue
            if r.get("min_x") and (stake/med if med else 0)<r["min_x"]: continue   # manual size gate (config prop_overrides min_x)
            votes[p.get("token_id")].append(dict(p=p,w=w,r=r,stake=stake,x=stake/med if med else None,lg=lg,pt=pt,m=m))
    out=[]
    for tok,Hs in votes.items():
        p=Hs[0]["p"]; m=Hs[0]["m"]; lg,pt=Hs[0]["lg"],Hs[0]["pt"]
        sz=sum(h["p"].get("current_size") or 0 for h in Hs); entry=sum(h["stake"] for h in Hs)/sz if sz else None
        best=max(Hs,key=lambda h:(h["r"]["status"]=="keep",h["r"]["score"]))
        ae=best["p"].get("avg_price"); we=None if ae is None else round(float(ae),4)
        stake=float(best["r"].get("stake_usd") or STAKE)   # per-rule stake (config prop_overrides stake_usd) else default
        row=dict(title=p.get("title"),outcome=p.get("outcome"),global_slug=p.get("slug"),league=lg,prop_type=pt,entry=round(entry or 0,4),
            current_price=p.get("current_price"),tier=best["r"]["status"],score=best["r"]["score"],
            holders=[dict(name=h["r"]["name"][:24],wallet=h["w"],segment=f'{h["lg"]}|prop:{h["r"]["prop_type"]}',status=h["r"]["status"],tier=h["r"]["status"],seg_n=h["r"]["n"],
                          seg_flat_roi=h["r"]["flat_roi"],dollar_roi=h["r"].get("dollar_roi"),stake=round(h["stake"]),x_median=None if h["x"] is None else round(h["x"],2),
                          min_x=h["r"].get("min_x"),flag=h["r"].get("flag")) for h in Hs],warnings=[],
            source_wallet=best["w"],source_name=best["r"].get("name"),source_segment=f'{lg}|prop:{best["r"]["prop_type"]}',source_tier=best["r"]["status"],
            source_manual=best["r"].get("manual"),source_x_median=None if best["x"] is None else round(best["x"],2),source_stake=round(best["stake"]),
            source_entry=we,stake=stake)
        if we is None: row["skip"]="source wallet entry unknown"; out.append(row); continue
        row["token"]=tok; row["opp_token"]=p.get("opposite_token_id") or p.get("opposite_asset")
        two=[h["r"]["name"] for h in Hs if len(mine[(h["w"],p.get("condition_id"))])>1]
        if two: row["warnings"].append("two-sided holder: "+", ".join(two))
        opp=holders.get(p.get("opposite_token_id") or p.get("opposite_asset") or "",[])
        if opp: row["warnings"].append("other side held by: "+"; ".join(f'{o["name"][:20]} ${o["stake"]:,} ({o["status"]})' for o in opp))
        if entry is None or not (PX_MIN<=entry<=PX_MAX): row["skip"]=f"entry {entry} outside {PX_MIN}-{PX_MAX}"; out.append(row); continue
        if not (PREF_LO<=entry<=PREF_HI): row["warnings"].append("outside preferred 40-60c")
        ut=us_market_type(lg,pt)
        if not ut: row["skip"]=f"no US mapping for {lg}|{pt}"; out.append(row); continue
        e=resolve_us_event(c,usev,lg,m.group(2),m.group(3),m.group(4),p.get("title") or "")
        if not e: row["skip"]="event not on US"; out.append(row); continue
        E=usev(e); name=norm((p.get("title") or "").split(":")[0])
        ln=line_of(p.get("slug"),p.get("title"))
        if pt in ("anytime_td","first_td","anytime_goalscorer"): thr=1
        elif pt=="2plus_td": thr=2
        elif pt in ("double_double","triple_double"): thr=None
        else: thr=math.floor(ln)+1 if ln is not None else None
        cands=[x for x in E.get("markets",[]) if x.get("sportsMarketType")==ut and name and name in norm((re.match(r"Will (.+?) (?:record|score|throw|catch|rush|pass|make|have|get|hit)",x.get("question") or "") or [None,""])[1])]
        if not cands: row["skip"]=f"player/prop not on US ({e}, {ut})"; out.append(row); continue
        def gte(x):
            g=re.search(r"-gte(\d+)$",x["slug"]); return int(g.group(1)) if g else 1
        if pt in ("first_td","double_double","triple_double") or thr is None: hit=cands
        else: hit=[x for x in cands if gte(x)==thr]
        if not hit:
            row["skip"]=f"US ladder has no {thr}+ rung (has {sorted(gte(x) for x in cands)})"; out.append(row); continue
        um=hit[0]; o=(p.get("outcome") or "").lower(); long=o in ("over","yes")
        if o not in ("over","under","yes","no"): row["skip"]=f"unexpected outcome {o}"; out.append(row); continue
        intent="ORDER_INTENT_BUY_LONG" if long else "ORDER_INTENT_BUY_SHORT"
        tick=float(um.get("orderPriceMinTickSize") or 0.001)
        try:
            b=c.markets.bbo(um["slug"])["marketData"]; bA=float(b["bestAsk"]["value"]) if b.get("bestAsk") else None; bB=float(b["bestBid"]["value"]) if b.get("bestBid") else None
        except Exception as x: row["skip"]=f"no US quote ({type(x).__name__})"; out.append(row); continue
        ask,bid=(bA,bB) if long else ((1-bB) if bB is not None else None,(1-bA) if bA is not None else None)
        row.update(us_market=um["slug"],us_question=um.get("question"),us_intent=intent,us_side=("YES" if long else "NO"),us_ask=None if ask is None else round(ask,4),us_bid=None if bid is None else round(bid,4))
        if ask is None: row["skip"]="no US ask"; out.append(row); continue
        row["drift_c"]=round((ask-we)*100,2)
        if ask-we>MAXDRIFT+1e-9: row["skip"]=f'drift: ask {ask:.3f} is {(ask-we)*100:.1f}c above {best["r"]["name"][:20]}\'s entry {we:.3f} (max {MAXDRIFT*100:.0f}c)'; out.append(row); continue
        rest=round(math.floor(min(we,ask-max(UNDER,tick))/tick+1e-9)*tick,4)   # 2026-12-01: min(source wallet's entry, ask-1c)
        if rest<=0.01: row["skip"]="no valid resting price"; out.append(row); continue
        gst=um.get("gameStartTime") or E.get("gameStartTime") or E.get("startDate")
        try: g=dt.datetime.fromisoformat(gst.replace("Z","+00:00"))
        except Exception: g=None
        if g and g<=dt.datetime.now(dt.timezone.utc): row["skip"]="game already started"; out.append(row); continue
        qty=max(1,int(stake/rest))
        row.update(rest_price=rest,qty=qty,cost=round(qty*rest,2),ask_vs_entry=round(ask-entry,4),
            taker_fee_if_crossed=round(0.095*qty*ask*(1-ask),2),start_pt=g.astimezone(PT).strftime("%a %b %d %I:%M %p PT") if g else None,
            good_till=(g-dt.timedelta(minutes=GTD_LEAD_MIN)).strftime("%Y-%m-%dT%H:%M:%SZ") if g else None,
            send_price=rest if long else round(1-rest,4))
        out.append(row)
    # Edge+SPLIT vs keep/watch holders on the opposite rung (drop/untracked ignored)
    by_tok={r.get("token"):r for r in out if r.get("token")}
    prop_flipped,prop_skipped=[],[]
    for r in list(out):
        if "skip" in r: continue
        tok,opp=r.get("token"),r.get("opp_token")
        seg=(r.get("holders") or [{}])[0].get("segment")
        opp_votes=votes.get(opp) or []
        opp_kw=cr.ranked_same_seg(
            [dict(name=h["r"]["name"],wallet=h["w"],segment=f'{h["lg"]}|prop:{h["r"]["prop_type"]}',
                  status=h["r"]["status"],tier=h["r"]["status"],seg_n=h["r"]["n"],n=h["r"]["n"],
                  dollar_roi=h["r"].get("dollar_roi"),flat_roi=h["r"].get("flat_roi"),
                  stake=round(h["stake"]),x=h["x"],x_median=None if h["x"] is None else round(h["x"],2))
             for h in opp_votes], seg)
        d=cr.decide(r.get("holders") or [], opp_kw)
        r["conflict_detail"]=d["line"]
        if d["decision"]=="no_ranked_opp":
            r["conflict_decision"]="no_ranked_opp"
            continue
        r["conflict_line"]=f"{cr.decision_label(d)}. {d['line']}"
        if d["decision"] in ("edge_cand","unscored"):
            r["conflict_decision"]=d["decision"]; continue
        if d["decision"]=="split":
            r["conflict_decision"]="split"
            r["skip"]=f"SPLIT: record and size disagree. {d['line']}"
            prop_skipped.append(r); continue
        if d["decision"]=="edge_opp":
            mate=by_tok.get(opp)
            if mate is not None and "skip" not in mate:
                r["conflict_decision"]="edge_opp_flip"
                r["skip"]=f"EDGE opposite: flipped to {mate.get('outcome')} ({mate.get('us_market') or 'other side'}). {d['line']}"
                mate["conflict_decision"]=mate.get("conflict_decision") or "flipped_to"
                mate["flipped_from"]=f"{r.get('outcome')} / {r.get('title')}"
                mate["conflict_line"]=f"FLIPPED TO THIS SIDE from {r.get('outcome')}. {d['line']}"
                prop_flipped.append((r,mate)); prop_skipped.append(r); continue
            r["conflict_decision"]="edge_opp_drop"
            r["skip"]=f"EDGE opposite, flip does not meet rules (opposite rung is not a qualifying prop candidate). {d['line']}"
            prop_skipped.append(r)

    out.sort(key=lambda r:("skip" in r,r["tier"]!="keep",-(r["score"] or 0)))
    json.dump(dict(generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),stake=STAKE,rankings=R.get("generated_at"),
                   conflict_rule="edge_split_2026-11-21",n_flipped=len(prop_flipped),n_conflict_skipped=len(prop_skipped),picks=out),
              open("v4_cache/prop_candidates.json","w"),indent=1,default=str)
    ok=[r for r in out if "skip" not in r]
    if gated: print(f"generic watch prop segments gated out by form ({len(gated)}): "+", ".join(f"{n} {l}|{t}" for n,l,t in sorted(gated)))
    print(f"{len(wallets)} prop wallets scanned | {len(ok)} US-mappable prop picks ({len(out)} candidates, {len(prop_skipped)} conflict-skipped, {len(prop_flipped)} flipped) -> v4_cache/prop_candidates.json")
    for r in ok:
        print(f'== [{r["tier"]}] score {r["score"]*100:+.1f}% | {r["title"]} -> {r["outcome"]} | {r["start_pt"]}')
        print(f'   US {r["us_market"]} ({r["us_side"]}): ask {r["us_ask"]} bid {r["us_bid"]} | their entry {r["entry"]:.3f} | REST {r["qty"]} @ {r["rest_price"]:.3f} = ${r["cost"]:.2f}')
        print(f'   SOURCE: {r.get("source_name")} {r.get("source_wallet")} | {r.get("source_segment")} [{r.get("source_tier")}] | {r.get("source_x_median")}x usual | their entry {r.get("source_entry")} | drift {r.get("drift_c")}c | stake ${r.get("stake")}')
        for h in r["holders"]:
            droi=h.get("dollar_roi"); droi_s="n/a" if droi is None else f"{droi*100:+.1f}%"
            print(f'   - {h["name"]} [{h["status"]}] {h["segment"]} n={h["seg_n"]} flat {h["seg_flat_roi"]*100:+.1f}% $ROI {droi_s} | ${h["stake"]:,} ({h["x_median"]}x median)'
                  +(f' | size gate >={h["min_x"]}x' if h.get("min_x") else '')+(f' | FLAG: {h["flag"]}' if h.get("flag") else ''))
        if r.get("conflict_line"):
            print(f'   !! CONFLICT [{r.get("conflict_decision")}]: {r["conflict_line"]}')
        for w_ in r["warnings"]: print("   !!",w_)
    if prop_flipped or prop_skipped:
        print("\n===== PROP CONFLICT DECISIONS: SKIPPED =====")
        for r in prop_skipped:
            print(f'   SKIP [{r.get("conflict_decision")}] {r.get("title")} -> {r.get("outcome")}: {r.get("skip")}')
        print("===== PROP CONFLICT DECISIONS: FLIPPED =====")
        if not prop_flipped: print("   (none)")
        for src,dst in prop_flipped:
            print(f'   FLIP {src.get("title")} -> {src.get("outcome")}  ==>  {dst.get("outcome")} ({dst.get("us_market")})')
            print(f'      {src.get("conflict_detail") or dst.get("conflict_line")}')
    for r in out:
        if "skip" in r and r not in prop_skipped: print(f'   skip: {r["title"]} -> {r["outcome"]} ({r["holders"][0]["name"]}): {r["skip"]}')
if __name__=="__main__": main()
