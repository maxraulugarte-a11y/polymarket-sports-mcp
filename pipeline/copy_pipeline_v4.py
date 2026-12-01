"""Specialist copy pipeline v4 - READ-ONLY + orders.preview only. NEVER calls orders.create / cancel.

What v4 adds on top of v3 (see sizing_report.md):
  * Ranking: every (wallet, league|bet type) segment gets a credibility score = empirical-Bayes shrunk flat-copy ROI
    over the wallet's pre-game, held-to-settlement bets (prior mean/variance estimated across all ~900 segments).
    Picks are sorted by tier (keep before watch) and then by that score. Walk-forward test: the score mostly identifies
    BAD segments (bottom quintile clearly worse); its top decile is only ~+1-2 pts better than the rest, within noise.
  * Tiers (from v4_cache/rankings.json, built by bt/rankings_now.py; refresh with --refresh):
      keep  = v3 rule (core wallet: >=100 settled, own ROI>=0, hold>=70%, >=50% stake in one league, <30% two-sided,
              >=60 days history, CLV>0) in its main league, segment flat ROI>0 over >=30 bets, no totals, AND shrunk score>0
      watch = not keep, but segment shrunk score>0 over >=100 clean bets, no totals, hold>=70%, two-sided<30%, >=60 days,
              wallet own $ROI>=0 (backtest: same tier with own ROI<0 was -0.4% maker vs +6.0% with own ROI>=0)
              (this is how the NFL credibility candidates enter, e.g. BreakTheBank nfl|spread; lower confidence)
  * Stake: base $5. Conviction scaling clamp(5*sqrt(their stake / their median stake), 3, 12) ONLY for "proven sizers"
    (Spearman(size multiple, outcome z) > 0 with p < 0.001, n >= 200 clean bets, above-median ROI > below-median ROI,
    $-weighted ROI > flat ROI). As of Nov 8 2026 NO wallet qualifies, so every pick is $5 flat. Walk-forward test found
    no sizing signal (pooled Spearman about -0.02), so this gate is deliberately strict.
  * Daily exposure cap: 25% of current buying power, filled in priority order; the rest are marked over_cap.
  * Conflict rule (Edge+SPLIT, default 2026-11-21): ignore drop/off-segment opposition. HomeRunHazard NBA
    spreads and imjustkenisghey CFB moneylines are exempt. Against keep/watch opposition in the same segment,
    compare both sides on segment $ROI and size vs usual. Both favor the candidate -> keep; both favor the
    opposite -> flip if that side otherwise meets the rules, else drop; disagreement -> SPLIT skip. Decisions
    and both-sides stats are printed; skipped and flipped items are listed in a separate section.
  * 2026-12-01 review (user-approved): config blocked_leagues (esports) never scanned; default stake from config
    default_stake_usd ($15) with per-rule stake_usd (HomeRunHazard $7.50); generic (non-override) watch segments must pass
    form_gate.py (own last-21d settled 40-60c bets: n>=20, win>=52.5%, ROI>0; config generic_watch_form); every candidate
    carries source_wallet/source_name/source_segment/source_x_median/source_entry (the copied wallet's own entry);
    rest at min(source wallet's entry, ask-1c) and skip when the ask is > max_drift_c (3c) above that entry.
  * Execution: resting (maker, fee-free) limit at or below the trader's average entry and strictly below the US ask,
    rounded down to the market tick, post-only (participateDontInitiate), GOOD_TILL_DATE expiring 5 min before kickoff.
    Taker (IOC at the ask, fee 0.095*C*p*(1-p)) only if unfilled near kickoff AND the user approves.
Usage:  python copy_pipeline_v4.py [--refresh] [--include-watch/--no-watch] [--props | --props-only]  (props: prop_scan.py)   (--refresh runs bt/weekly_refresh.sh)
Outputs v4_cache/candidates_v4.json. Reuses v3 caches/specialists if present (read-only; never writes v3_cache).
"""
import os,sys,json,math,time,random,collections,statistics as st,datetime as dt
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import types
C4="v4_cache"; os.makedirs(C4,exist_ok=True)
def _load_v3():
    """Load v3's helpers without its import-time 335 MB events-cache read (and without ever writing v3_cache).
    Live position checks re-fetch their events anyway; --refresh reads v3_cache/events.json explicitly."""
    src=open(os.path.join(os.path.dirname(os.path.abspath(__file__)),"copy_pipeline_v3.py")).read()
    src=src.replace('EV=load(f"{C}/events.json",None)','EV=load("v4_cache/events.json",None)').replace('if EV is None: EV=load("bt/cache/events.json",{})','if EV is None: EV={}')
    src=src.replace('CLOSE=load(f"{C}/close.json",None)','CLOSE=load("v4_cache/close.json",None) or load(f"{C}/close.json",None)')
    m=types.ModuleType("copy_pipeline_v3_helpers"); m.__file__="copy_pipeline_v3.py"; exec(compile(src,"copy_pipeline_v3.py","exec"),m.__dict__); return m
v3=_load_v3()                           # helpers only; v3.build()/main() are NOT called
import conflict_rule as cr
PX_LO,PX_HI,MIN_POS,BASE,SMIN,SMAX,CAP_FRAC,GTD_LEAD_MIN=0.40,0.85,100,5.0,3.0,12.0,0.25,5
SIZER_P,SIZER_N=0.001,200
MIN_X=0.5   # ignore token positions: the copied holder must be at >=0.5x their median stake
NOW=dt.datetime.now(dt.timezone.utc)
def load(f,d):
    try: return json.load(open(f))
    except Exception: return d
def stake_for(x,proven):
    if not proven: return BASE
    return round(min(SMAX,max(SMIN,BASE*math.sqrt(max(x,0)))),2)
def proven_sizer(s):
    return bool(s) and s.get("tested") and (s.get("n") or 0)>=SIZER_N and (s.get("spearman") or 0)>0 and (s.get("p") if s.get("p") is not None else 1)<SIZER_P \
        and (s.get("roi_above_median") or -9)>(s.get("roi_below_median") or 9) and (s.get("stake_weighted_roi") or -9)>(s.get("flat_roi") or 9)
# ---------------- ranking refresh (live, per wallet) ----------------
def spearman(x,y):
    def rk(a):
        o=sorted(range(len(a)),key=lambda i:a[i]); r=[0]*len(a); i=0
        while i<len(o):
            j=i
            while j+1<len(o) and a[o[j+1]]==a[o[i]]: j+=1
            for k in range(i,j+1): r[o[k]]=(i+j)/2
            i=j+1
        return r
    n=len(x); a,b=rk(x),rk(y); ma,mb=st.mean(a),st.mean(b)
    sa=math.sqrt(sum((u-ma)**2 for u in a)); sb=math.sqrt(sum((u-mb)**2 for u in b))
    if not sa or not sb: return None,None
    rho=sum((u-ma)*(v-mb) for u,v in zip(a,b))/(sa*sb); return rho,0.5*math.erfc(rho*math.sqrt(n-1)/math.sqrt(2))
def refresh_wallet(w,name,prior):
    """Recompute this wallet's segment scores + sizing stats from its live activity (same definitions as bt/sizing.py)."""
    A,capped=v3.activity(w)
    rows=[r for r in v3.bets_from_activity(A) if r["res"] is not None and r["stake"]>=10]
    if not rows: return []
    for r in rows:
        r["pre"]=bool(r["gst"]) and bool(r["first"]) and r["first"]<r["gst"]; r["ret"]=r["res"]/r["entry"]-1
    cost=sum(r["cost"] for r in rows); lg=collections.Counter()
    for r in rows: lg[r["league"]]+=r["stake"]
    top,tc=lg.most_common(1)[0]; first=min((a["timestamp"] for a in A),default=time.time())
    age=(time.time()-first)/86400 if not capped else max(60,(time.time()-first)/86400)
    pre=[r for r in rows if r["pre"]]; random.seed(w); clv=[]
    for r in random.sample(pre,min(60,len(pre))):
        c=v3.close_px(r["token"],r["gst"])
        if c is not None: clv.append(c-r["entry"])
    W=dict(n=len(rows),own_roi=sum(r["pnl"] for r in rows)/cost if cost else 0,hold=sum(r["held"] for r in rows)/len(rows),two=sum(r["two"] for r in rows)/len(rows),
           league=top,conc=tc/sum(lg.values()),median=st.median(r["stake"] for r in rows),age=age,clv=st.mean(clv) if len(clv)>=30 else None)
    clean=[r for r in rows if r["pre"] and r["held"] and 0.05<=r["entry"]<=0.95]
    siz=dict(tested=False)
    if len(clean)>=100:
        med=st.median(r["stake"] for r in clean); xs=[r["stake"]/med for r in clean]; zs=[(r["res"]-r["entry"])/math.sqrt(r["entry"]*(1-r["entry"])) for r in clean]
        rho,p=spearman(xs,zs); hi=[r["ret"] for r,x in zip(clean,xs) if x>1]; lo=[r["ret"] for r,x in zip(clean,xs) if x<=1]
        siz=dict(tested=True,n=len(clean),spearman=rho,p=p,roi_above_median=st.mean(hi) if hi else None,roi_below_median=st.mean(lo) if lo else None,
                 flat_roi=st.mean(r["ret"] for r in clean),stake_weighted_roi=sum(r["stake"]*r["ret"] for r in clean)/sum(r["stake"] for r in clean))
    seg=collections.defaultdict(list); allseg=collections.defaultdict(list)
    for r in clean: seg[f'{r["league"]}|{r["type"]}'].append(r)
    for r in rows: allseg[f'{r["league"]}|{r["type"]}'].append(r["ret"])
    core=W["n"]>=100 and W["own_roi"]>=0 and W["hold"]>=0.7 and W["conc"]>=0.5 and W["two"]<0.3 and W["age"]>=60 and W["clv"] is not None and W["clv"]>0
    out=[]
    for k,L in seg.items():
        if len(L)<30: continue
        n=len(L); m=st.mean(r["ret"] for r in L); v=sum((1-r["entry"])/r["entry"] for r in L)/n**2
        B=prior["tau2"]/(prior["tau2"]+v) if prior["tau2"]+v>0 else 0; sh=prior["mu"]+B*(m-prior["mu"])
        lgk,typ=k.split("|"); fl=allseg.get(k,[])
        keep=core and lgk==top and typ!="total" and len(fl)>=30 and st.mean(fl)>0 and sh>0
        watch=(not keep) and sh>0 and n>=100 and typ!="total" and W["hold"]>=0.7 and W["two"]<0.3 and W["age"]>=60 and W["own_roi"]>=0
        out.append(dict(wallet=w,name=name,league=lgk,bet_type=typ,seg_bets=n,seg_flat_roi=round(m,4),shrunk_score=round(sh,4),lcb90=round(m-1.645*math.sqrt(v),4),
            wallet_settled=W["n"],wallet_own_roi=round(W["own_roi"],4),hold=round(W["hold"],3),two_sided=round(W["two"],3),main_league=top,conc=round(W["conc"],3),
            age_days=round(W["age"]),clv=None if W["clv"] is None else round(W["clv"],4),median_stake=round(W["median"],2),
            sizing={k2:(round(v2,4) if isinstance(v2,float) else v2) for k2,v2 in siz.items()},status="keep" if keep else ("watch" if watch else "drop"),
            refreshed_at=NOW.date().isoformat()))
    return out
def ranking_table(refresh=False):
    T=load(f"{C4}/rankings.json",None) or load("bt/rankings_now.json",None)
    if T is None: sys.exit("no rankings table: run bt/rankings_now.py first")
    if refresh:
        # Nov 12 2026: the old per-wallet refresh re-downloaded full histories through unthrottled v3.jget and fell back to
        # stale rows on Cloudflare 1015 errors. The bt/ pipeline is incremental, throttled, resumable and applies
        # config/manual_overrides.json; it installs the new v4_cache/rankings.json itself.
        import subprocess
        subprocess.run(["bash","bt/weekly_refresh.sh"],check=True)
        T=load(f"{C4}/rankings.json",None)
    import overrides; overrides.apply_game(T)   # config/manual_overrides.json re-applied at every scan (refresh-proof)
    return T
# ---------------- picks ----------------
def floor_tick(p,t): return math.floor(p/t+1e-9)*t
# Global (Gamma) vs Polymarket US team codes that differ (checked 2026-11-20 against US events.list). Fix for missed
# picks such as Pelicans (nop->no) and Suns (phx->pho) games that previously showed as "event not on US".
from us_events import resolve_us_event, TEAM_ALIAS
def us_alias(M,p):
    """Map Global event_slug (UTC date, -more-markets, league/team code diffs) -> US event_slug + slug."""
    e=p.get("event_slug") or ""; m=v3.GAME.match(e)
    if not m: return p
    import re as _re
    e_base=_re.sub(r"-more-markets$","",e)
    us_ev=resolve_us_event(M.c,M.ev,m.group(1),m.group(2),m.group(3),m.group(4),p.get("title") or "")
    if not us_ev: return p
    sl=p.get("slug") or ""
    suf=sl[len(e_base):] if sl.startswith(e_base) else (sl[len(e):] if sl.startswith(e) else "")
    return dict(p,event_slug=us_ev,slug=us_ev+suf)
def main():
    from polymarket_us import PolymarketUS
    import copy_pipeline as v2
    include_watch="--no-watch" not in sys.argv
    T=ranking_table("--refresh" in sys.argv)
    import overrides as OV, form_gate as FG
    global BASE,SMIN,SMAX
    CFG=OV.load_cfg(); BLOCK=OV.blocked(CFG); EXE=OV.execution(CFG)
    if CFG.get("default_stake_usd"):   # 2026-12-01: default stake from config (proven-sizer band scales with it)
        k=float(CFG["default_stake_usd"])/BASE; BASE,SMIN,SMAX=BASE*k,SMIN*k,SMAX*k
    MAXDRIFT=float(EXE["max_drift_c"])/100; UNDER=float(EXE["rest_under_ask_c"])/100
    FS=FG.settings(CFG); GF=FG.game_form(CFG) if FS.get("enabled",True) else {}
    form_gated=[]; blocked_n=0
    allowed={}
    for r in T["rows"]:
        if r["league"].lower() in BLOCK: blocked_n+=1; continue   # esports etc. (config blocked_leagues)
        if r["status"]=="keep" or (include_watch and r["status"]=="watch"):
            sg=f'{r["league"]}|{r["bet_type"]}'
            if FS.get("enabled",True) and OV.is_generic_watch(r):
                f=GF.get((r["wallet"],sg))
                if not FG.passes(f,FS): form_gated.append((r.get("name") or r["wallet"][:10],sg,f)); continue
            allowed[(r["wallet"],sg)]=r
    # v3 specialists (if its run has finished) contribute their segments as keep, unless our score says <=0
    for w,sp in load("v3_cache/specialists_v3.json",{}).items():
        for sg in sp.get("segments",[]):
            if (w,sg) in allowed or sg.split("|")[0].lower() in BLOCK: continue
            known=[r for r in T["rows"] if r["wallet"]==w and f'{r["league"]}|{r["bet_type"]}'==sg]
            if known and known[0]["shrunk_score"]<=0: continue
            allowed[(w,sg)]=dict(wallet=w,name=sp.get("name",w[:10]),league=sg.split("|")[0],bet_type=sg.split("|")[1],shrunk_score=known[0]["shrunk_score"] if known else None,
                                 status="keep",median_stake=sp.get("median_bet") or 0,sizing=(known[0]["sizing"] if known else {}),seg_bets=known[0]["seg_bets"] if known else None)
    # special_rules (config/manual_overrides.json): wallet-specific rule replaces the generic tier test for that segment,
    # so e.g. HomeRunHazard nba|spread is scanned even though the generic ranking marks it drop.
    SPECIAL={}
    for o in T.get("special_rules",[]):   # set from config/manual_overrides.json by overrides.apply_game
        w=o["wallet"].lower(); sg=f'{o["league"]}|{o["bet_type"]}'
        if o["league"].lower() in BLOCK: continue
        if (w,sg) in allowed: allowed[(w,sg)]=dict(allowed[(w,sg)],special_rule=o)
        if (w,sg) in allowed and o.get("min_x") is None and o.get("usual_size_usd") is None: continue   # rule only adjusts an allowed segment (e.g. price floor)
        r=next((r for r in T["rows"] if r["wallet"]==w and f'{r["league"]}|{r["bet_type"]}'==sg),{})
        SPECIAL[(w,sg)]=dict(r,wallet=w,name=o.get("name") or r.get("name") or w[:10],league=o["league"],bet_type=o["bet_type"],status="special",
            computed_status=r.get("status"),shrunk_score=r.get("shrunk_score"),median_stake=o.get("usual_size_usd") or r.get("median_stake") or 0,special_rule=o)
    wallets={w for w,_ in allowed}|{w for w,_ in SPECIAL}
    holders_by_tok=collections.defaultdict(list); special_pos=collections.defaultdict(list)
    print(f"{len(allowed)} allowed segments from {len(wallets)} wallets ({sum(a['status']=='keep' for a in allowed.values())} keep)",flush=True)
    print(f"blocked leagues {sorted(BLOCK)}: {blocked_n} ranking segments excluded; default stake ${BASE:.2f}; rest at min(wallet entry, ask-{UNDER*100:.0f}c), skip if ask > wallet entry +{MAXDRIFT*100:.0f}c",flush=True)
    print(f"generic watch form gate (last {FS['window_days']}d, {FS['price_lo']:.2f}-{FS['price_hi']:.2f}, n>={FS['min_n']}, win>={FS['min_win']:.1%}, ROI>{FS['min_roi']:+.1%}): {len(form_gated)} generic watch segments gated out",flush=True)
    c=PolymarketUS(key_id=os.environ["POLYMARKET_KEY_ID"],secret_key=os.environ["POLYMARKET_SECRET_KEY"])
    bp=float(c.account.balances()["balances"][0]["buyingPower"]); cap=round(CAP_FRAC*bp,2)
    votes=collections.defaultdict(list); held=set()
    for w in wallets:
        pos=[]; cur=None
        while True:
            q=dict(user=w,status="OPEN",limit=500)
            if cur: q["cursor"]=cur
            d=v3.jget(f"{v3.D}/positions",**q) or {}; pos+=d.get("data",[]); cur=(d.get("pagination") or {}).get("next_cursor")
            if not cur or len(pos)>=3000: break
        for p in pos:
            es=p.get("event_slug") or ""
            if not v3.GAME.match(es) or not (0.02<(p.get("current_price") or 0)<0.98): continue
            E=v3.event(es,refresh=True); M=(E or {}).get("markets",{}).get(p["condition_id"]) or {}
            typ=v3.mtype(p.get("slug") or "",M.get("type")); stake=(p.get("avg_price") or 0)*(p.get("current_size") or 0)
            if stake<MIN_POS: continue
            if es.split("-")[0].lower() in BLOCK: continue
            held.add(p.get("token_id")); sg=f'{es.split("-")[0]}|{typ}'; a=allowed.get((w,sg))
            holders_by_tok[p.get("token_id")].append(dict(w=w,seg=sg,stake=round(stake),tier=(a or {}).get("status") or ("special" if (w,sg) in SPECIAL else "off-segment")))
            if (w,sg) in SPECIAL:
                sp=SPECIAL[(w,sg)]; med=sp["median_stake"] or 0
                special_pos[(w,es)].append(dict(p=p,w=w,a=sp,stake=stake,x=stake/med if med else 1.0,seg=sg,gst=v3.ts(M.get("gst")) or v3.ts((E or {}).get("start"))))
                continue
            if not a or (typ=="total" and not a.get("allow_total")): continue   # totals only via a config keep/watch override
            med=a.get("median_stake") or 0
            if a.get("min_x") and (stake/med if med else 0)<a["min_x"]: continue   # manual size gate (config min_x)
            votes[p["token_id"]].append(dict(p=p,w=w,a=a,stake=stake,x=stake/med if med else 1.0,seg=sg,gst=v3.ts(M.get("gst")) or v3.ts((E or {}).get("start"))))
    # special rule: only his single biggest position in this segment per game, and only at >= min_x (1.2x) his usual size,
    # even if he holds both sides (his other side is ignored, never mirrored)
    for (w,es),L in special_pos.items():
        b=max(L,key=lambda h:h["stake"]); mx=b["a"]["special_rule"].get("min_x",1.2)
        if b["x"]>=mx: votes[b["p"]["token_id"]].append(b)
    # config-enabled totals (allow_total): a wallet that ladders several O/U lines in one game counts only on its single
    # biggest totals position per game, so one game cannot produce a pick per alt line
    best_tot={}
    for tok,L in votes.items():
        for h in L:
            if h["seg"].endswith("|total") and h["a"].get("allow_total"):
                k=(h["w"],h["p"].get("event_slug"))
                if k not in best_tot or h["stake"]>best_tot[k]["stake"]: best_tot[k]=h
    for tok in list(votes):
        votes[tok]=[h for h in votes[tok] if not (h["seg"].endswith("|total") and h["a"].get("allow_total")) or best_tot.get((h["w"],h["p"].get("event_slug"))) is h]
        if not votes[tok]: del votes[tok]
    WNAME={r["wallet"]:r["name"] for r in T["rows"] if r.get("name")}; WNAME.update({w:a["name"] for (w,_),a in list(allowed.items())+list(SPECIAL.items()) if a.get("name")})
    M=v2.Mapper(c); cands=[]
    def source_fields(h):
        """Who we are copying (2026-12-01): every candidate carries its source wallet, segment, size multiple and that wallet's own entry."""
        ae=h["p"].get("avg_price")
        return dict(source_wallet=h["w"],source_name=h["a"].get("name"),source_segment=h["seg"],source_tier=h["a"].get("status"),
                    source_manual=h["a"].get("manual"),source_x_median=round(h.get("x") or 0,2),source_stake=round(h["stake"]),
                    source_entry=None if ae is None else round(float(ae),4))
    def rankkey(h): return ((h["a"]["status"]=="keep"),h["a"]["status"]=="special",h["a"]["shrunk_score"] if h["a"]["shrunk_score"] is not None else -1)
    def candidate_from_votes(tok,H):
        """Build one candidate row from votes on tok. May set row['skip']. Never places orders."""
        row=_candidate_from_votes(tok,H)
        if not row.get("source_wallet"):
            q=[h for h in H if h.get("x",0)>=MIN_X]
            row.update(source_fields(max(q,key=rankkey) if q else max(H,key=lambda h:h.get("x",0))))
        return row
    def _candidate_from_votes(tok,H):
        p=H[0]["p"]
        opp_tok=p.get("opposite_token_id")
        opp=[dict(h,name=WNAME.get(h["w"],h["w"][:10])) for h in holders_by_tok.get(opp_tok,[])]
        self_two=[h for h in opp if h["w"] in {x["w"] for x in H}]
        conflict=None
        if opp:
            conflict="; ".join(f'{h["name"][:20]} holds other side ${h["stake"]:,} ({h["seg"]}, {h["tier"]})' for h in opp)
            if self_two and not all(x["a"].get("status")=="special" for x in H): conflict="TWO-SIDED copied wallet: "+conflict
        sz=sum(h["p"]["current_size"] or 0 for h in H); entry=sum(h["stake"] for h in H)/sz if sz else None
        lo=min([PX_LO]+[float(x["a"]["special_rule"].get("min_entry",PX_LO)) for x in H if (x["a"].get("special_rule") or {}).get("allow_entry_below")])
        holders=[dict(name=h["a"]["name"][:24],wallet=h["w"],stake=round(h["stake"]),x_median=round(h["x"],2),segment=h["seg"],tier=h["a"]["status"],
                      score=h["a"]["shrunk_score"],seg_bets=h["a"].get("seg_bets"),dollar_roi=h["a"].get("seg_dollar_roi"),
                      flat_roi=h["a"].get("seg_flat_roi"),min_x=h["a"].get("min_x"),flag=h["a"].get("flag")) for h in H]
        if entry is None or not (lo<=entry<=PX_HI):
            return dict(title=p.get("title"),outcome=p.get("outcome"),event=p.get("event_slug"),entry=entry,token=tok,opp_token=opp_tok,
                        holders=holders,conflict_warning=conflict,gst=H[0]["gst"],skip=f"entry {entry} outside {lo}-{PX_HI}")
        gst=H[0]["gst"]
        if not gst or gst<=NOW.timestamp():
            return dict(title=p.get("title"),outcome=p.get("outcome"),event=p.get("event_slug"),entry=round(entry,4),token=tok,opp_token=opp_tok,
                        holders=holders,conflict_warning=conflict,gst=gst,skip="game already started")
        # Token-sized books (< MIN_X) never count as the copied holder and must not
        # block a same-side qualifying keep/watch (needed for Edge+SPLIT flips).
        qual=[h for h in H if h.get("x",0)>=MIN_X]
        if not qual:
            best=max(H,key=lambda h:h.get("x",0))
            return dict(title=p.get("title"),outcome=p.get("outcome"),event=p.get("event_slug"),entry=round(entry,4),token=tok,opp_token=opp_tok,
                        holders=holders,conflict_warning=conflict,gst=gst,tier=best["a"]["status"],score=best["a"]["shrunk_score"],
                        start_pt=dt.datetime.fromtimestamp(gst,v3.PT).strftime("%a %b %d %I:%M %p PT"),
                        skip=f"best holder only {best['x']:.2f}x usual (need >={MIN_X}x)")
        best=max(qual,key=rankkey)
        a=best["a"]; proven=proven_sizer(a.get("sizing")); stake=stake_for(best["x"],proven)
        reason=(f'{a["name"][:20]} {best["x"]:.1f}x usual size, proven sizer -> ${stake:.2f}' if proven else
                f'{a["name"][:20]} {best["x"]:.1f}x usual size, sizing not proven -> flat ${stake:.2f}')
        rs=(a.get("special_rule") or {}).get("stake_usd") or a.get("stake_usd")   # per-rule stake (config stake_usd), e.g. HomeRunHazard $7.50
        if rs: stake=round(float(rs),2); reason=f'{a["name"][:20]} {best["x"]:.1f}x usual size, per-rule stake -> ${stake:.2f}'
        src=source_fields(best)
        row=dict(title=p["title"],outcome=p["outcome"],event=p["event_slug"],entry=round(entry,4),tier=a["status"],score=a["shrunk_score"],
            conflict_warning=conflict,special_rule=(a.get("special_rule") or {}).get("name"),
            wallets=len({h["w"] for h in H}),stake=stake,stake_reason=reason,gst=gst,token=tok,opp_token=opp_tok,
            holders=holders,start_pt=dt.datetime.fromtimestamp(gst,v3.PT).strftime("%a %b %d %I:%M %p PT"),**src)
        if src["source_entry"] is None: row["skip"]="source wallet entry unknown"; return row
        p_us=us_alias(M,p); mp,why=M.map(p_us)
        if not mp: row["skip"]=f"not on US: {why}"; return row
        m,intent,label,_=mp; row.update(us_market=m,us_intent=intent,us_label=label)
        if any(x in BLOCK for x in str(m).lower().split("-")[1:2]): row["skip"]=f"blocked league ({m})"; return row
        try:
            ev=M.ev(p_us["event_slug"]) or {}
            tick=next((float(x.get("orderPriceMinTickSize") or 0.001) for x in ev.get("markets",[]) if x.get("slug")==m),0.001) if ev else 0.001
            b=c.markets.bbo(m)["marketData"]; bA=float(b["bestAsk"]["value"]) if b.get("bestAsk") else None; bB=float(b["bestBid"]["value"]) if b.get("bestBid") else None
            ask,bid=(bA,bB) if intent.endswith("LONG") else ((1-bB) if bB is not None else None,(1-bA) if bA is not None else None)
        except Exception as x: row["skip"]=f"no US quote ({type(x).__name__})"; return row
        if ask is None: row["skip"]="no US ask"; return row
        we=src["source_entry"]; row.update(us_ask=round(ask,4),drift_c=round((ask-we)*100,2))
        if ask-we>MAXDRIFT+1e-9: row["skip"]=f"drift: ask {ask:.3f} is {(ask-we)*100:.1f}c above {a['name'][:20]}'s entry {we:.3f} (max {MAXDRIFT*100:.0f}c)"; return row
        rest=floor_tick(min(we,ask-max(UNDER,tick)),tick); rest=round(rest,4)   # 2026-12-01: rest at min(source wallet's entry, ask-1c)
        if rest<=0.01: row["skip"]="no valid resting price"; return row
        qty=max(1,int(stake/rest)); px=rest if intent.endswith("LONG") else round(1-rest,4)
        row.update(us_ask=round(ask,4),us_bid=None if bid is None else round(bid,4),tick=tick,rest_price=rest,qty=qty,cost=round(qty*rest,2),
                   taker_fee_if_crossed=round(0.095*qty*ask*(1-ask),2),
                   fill_note=("at/above best bid - likely to fill" if bid is not None and rest>=bid-1e-9 else f"{(bid-rest)*100:.1f}c below best bid - may not fill" if bid is not None else "empty bid side"),
                   ask_vs_entry=round(ask-entry,4))
        gtt=dt.datetime.fromtimestamp(gst-GTD_LEAD_MIN*60,dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        req=dict(marketSlug=m,intent=intent,type="ORDER_TYPE_LIMIT",price={"value":f"{px}","currency":"USD"},quantity=qty,
                 tif="TIME_IN_FORCE_GOOD_TILL_DATE",goodTillTime=gtt,participateDontInitiate=True)
        try:
            o=c.orders.preview({"request":req})["order"]; row["preview"]=dict(outcome=o.get("marketMetadata",{}).get("outcome"),tif=o.get("tif"),good_till=o.get("goodTillTime"),
                maker_bps=o.get("makerCommissionsBasisPoints")); row["request"]=req
        except Exception as x: row["skip"]=f"preview error {type(x).__name__}: {str(x)[:120]}"
        return row

    # existing-candidate tokens that passed the original entry/size/timing gates (same as pre-rule v4)
    for tok,H in votes.items():
        p=H[0]["p"]
        sz=sum(h["p"]["current_size"] or 0 for h in H); entry=sum(h["stake"] for h in H)/sz if sz else None
        lo=min([PX_LO]+[float(x["a"]["special_rule"].get("min_entry",PX_LO)) for x in H if (x["a"].get("special_rule") or {}).get("allow_entry_below")])
        if entry is None or not (lo<=entry<=PX_HI): continue
        gst=H[0]["gst"]
        if not gst or gst<=NOW.timestamp(): continue
        qual=[h for h in H if h.get("x",0)>=MIN_X]
        if not qual: continue
        cands.append(candidate_from_votes(tok,H))

    def apply_conflict_rule(cands):
        """Annotate / skip / flip using Edge+SPLIT. Mutates cands (may append a flip)."""
        by_tok={r.get("token"):r for r in cands if r.get("token")}
        flipped,skipped=[],[]
        for r in list(cands):
            if "skip" in r and not r.get("conflict_decision"): continue
            tok,opp=r.get("token"),r.get("opp_token")
            seg=(r.get("holders") or [{}])[0].get("segment")
            opp_votes=votes.get(opp) or []
            opp_kw=cr.ranked_same_seg(
                [dict(name=h["a"]["name"],wallet=h["w"],stake=round(h["stake"]),x=h["x"],x_median=round(h["x"],2),
                      segment=h["seg"],tier=h["a"]["status"],seg_bets=h["a"].get("seg_bets"),
                      dollar_roi=h["a"].get("seg_dollar_roi"),flat_roi=h["a"].get("seg_flat_roi"),a=h["a"])
                 for h in opp_votes], seg)
            d=cr.decide(r.get("holders") or [], opp_kw)
            exempt=cr.is_exempt_side(r.get("holders") or [])
            r["conflict_detail"]=d["line"]; r["conflict_exempt"]=exempt
            if d["decision"]=="no_ranked_opp":
                r["conflict_decision"]="no_ranked_opp"
                continue
            label=cr.decision_label(d,exempt=exempt)
            r["conflict_line"]=f"{label}. {d['line']}"
            # HomeRunHazard NBA spreads: never skip or flip away (special rule).
            # imjustkenisghey CFB moneylines: exempt from SPLIT skip, but if record and
            # size both favor a qualifying opposite side, still flip so we do not copy both sides of a moneyline.
            hrh_exempt=any(cr.is_exempt_holder(h) and (cr._seg(h) or "").lower()=="nba|spread" for h in (r.get("holders") or []))
            ken_exempt=any(cr.is_exempt_holder(h) and (cr._seg(h) or "").lower()=="cfb|moneyline" for h in (r.get("holders") or []))
            if hrh_exempt or (ken_exempt and d["decision"]!="edge_opp"):
                r["conflict_decision"]="exempt"
                continue
            if d["decision"] in ("edge_cand","unscored"):
                r["conflict_decision"]=d["decision"]
                continue
            if d["decision"]=="split":
                r["conflict_decision"]="split"
                r["skip"]=f"SPLIT: record and size disagree. {d['line']}"
                skipped.append(r)
                continue
            if d["decision"]=="edge_opp":
                mate=by_tok.get(opp)
                if mate is not None and "skip" not in mate:
                    r["conflict_decision"]="edge_opp_flip"
                    r["skip"]=f"EDGE opposite: flipped to {mate.get('outcome')} ({mate.get('us_label') or mate.get('us_market') or 'other side'}). {d['line']}"
                    mate["conflict_decision"]=mate.get("conflict_decision") or "flipped_to"
                    mate["flipped_from"]=f"{r.get('outcome')} / {r.get('us_label') or r.get('title')}"
                    mate["conflict_line"]=f"FLIPPED TO THIS SIDE from {r.get('outcome')}. {d['line']}"
                    flipped.append((r,mate))
                    skipped.append(r)
                    continue
                # Opposite is not already a live candidate: try to build it (must still meet price, size, US, etc.)
                if opp and opp in votes:
                    built=candidate_from_votes(opp,votes[opp])
                    if "skip" not in built:
                        built["conflict_decision"]="flipped_to"
                        built["flipped_from"]=f"{r.get('outcome')} / {r.get('us_label') or r.get('title')}"
                        built["conflict_line"]=f"FLIPPED TO THIS SIDE from {r.get('outcome')}. {d['line']}"
                        cands.append(built); by_tok[opp]=built
                        r["conflict_decision"]="edge_opp_flip"
                        r["skip"]=f"EDGE opposite: flipped to {built.get('outcome')} ({built.get('us_label') or built.get('us_market') or 'other side'}). {d['line']}"
                        flipped.append((r,built)); skipped.append(r)
                        continue
                    r["conflict_decision"]="edge_opp_drop"
                    r["skip"]=f"EDGE opposite, flip does not meet rules ({built.get('skip')}). {d['line']}"
                    skipped.append(r)
                    continue
                r["conflict_decision"]="edge_opp_drop"
                r["skip"]=f"EDGE opposite, flip does not meet rules (no qualifying opposite book). {d['line']}"
                skipped.append(r)
                continue
        return flipped,skipped

    flipped,conflict_skipped=apply_conflict_rule(cands)
    cands.sort(key=lambda r:("skip" in r,r.get("tier")!="keep",-(r["score"] if r.get("score") is not None else -1),-(r.get("wallets") or 0)))
    used=0.0
    for r in cands:
        if "skip" in r: continue
        if used+r["cost"]<=cap+1e-9: used+=r["cost"]; r["within_cap"]=True
        else: r["within_cap"]=False
    json.dump(dict(generated_at=NOW.isoformat(),buying_power=bp,daily_cap=cap,conflict_rule="edge_split_2026-11-21",
                   n_flipped=len(flipped),n_conflict_skipped=len(conflict_skipped),picks=cands),
              open(f"{C4}/candidates_v4.json","w"),indent=1,default=str)
    ok=[r for r in cands if "skip" not in r]
    print(f"\nbuying power ${bp:.2f}, daily cap ${cap:.2f} | {len(ok)} v4 picks ({len(cands)} candidates, {len(conflict_skipped)} conflict-skipped, {len(flipped)} flipped) -> {C4}/candidates_v4.json")
    for r in ok:
        print(f'== [{r["tier"]}{"" if r["within_cap"] else ", OVER CAP"}] score {(r["score"] or 0)*100:+.2f}% | {r["title"]} -> {r["outcome"]} | {r["start_pt"]}')
        print(f'   US {r["us_market"]} ({r["us_label"]}): ask {r["us_ask"]:.4f} bid {r["us_bid"]} | trader entry {r["entry"]:.4f} | REST {r["qty"]} @ {r["rest_price"]:.4f} = ${r["cost"]:.2f} ({r["fill_note"]})')
        print(f'   stake: {r["stake_reason"]}')
        print(f'   SOURCE: {r.get("source_name")} {r.get("source_wallet")} | {r.get("source_segment")} [{r.get("source_tier")}] | {r.get("source_x_median")}x usual | their entry {r.get("source_entry")} | drift {r.get("drift_c")}c')
        if r.get("special_rule"): print(f'   special rule: {r["special_rule"]} (ranking tier {r.get("tier")})')
        if r.get("conflict_line"): print(f'   !! CONFLICT [{r.get("conflict_decision")}]: {r["conflict_line"]}')
        elif r.get("conflict_warning"): print(f'   !! CONFLICT (info, drop/off-segment only): {r["conflict_warning"]}')
        for h in r["holders"]:
            droi=h.get("dollar_roi"); droi_s="n/a" if droi is None else f"{droi*100:+.1f}%"
            print(f'   - {h["name"]} [{h["tier"]}] ${h["stake"]:,} = {h["x_median"]}x median, {h["segment"]} (score {(h["score"] or 0)*100:+.2f}%, {h["seg_bets"]} bets, $ROI {droi_s})'
                  +(f' | size gate >={h["min_x"]}x' if h.get("min_x") else '')+(f' | FLAG: {h["flag"]}' if h.get("flag") else ''))
    if flipped or conflict_skipped:
        print("\n===== CONFLICT DECISIONS: SKIPPED =====")
        for r in conflict_skipped:
            print(f'   SKIP [{r.get("conflict_decision")}] {r.get("title")} -> {r.get("outcome")} | {r.get("start_pt")}')
            print(f'      {r.get("skip")}')
        print("===== CONFLICT DECISIONS: FLIPPED =====")
        if not flipped:
            print("   (none)")
        for src,dst in flipped:
            print(f'   FLIP {src.get("title")} -> {src.get("outcome")}  ==>  {dst.get("outcome")} ({dst.get("us_label") or dst.get("us_market")}) | {dst.get("start_pt")}')
            print(f'      {src.get("conflict_detail") or dst.get("conflict_line")}')
    for r in cands:
        if "skip" in r and r not in conflict_skipped: print(f'   skip: {r["title"]} -> {r["outcome"]}: {r["skip"]}')

if __name__=="__main__":
    if "--props-only" not in sys.argv: main()
    if "--props" in sys.argv or "--props-only" in sys.argv:   # player-prop scan (keep/watch prop segments) -> v4_cache/prop_candidates.json
        import prop_scan; prop_scan.main()
