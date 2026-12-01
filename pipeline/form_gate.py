"""Own-form gate for GENERIC (auto-ranked) watch segments (2026-12-01 review). Read-only; never trades.

A generic watch segment (status 'watch' from the rankings, not forced by config/manual_overrides.json) is copied only if
the wallet's OWN settled bets in that segment over the last `window_days` days, at entry prices price_lo..price_hi,
show n >= min_n, win% >= min_win and flat ROI > min_roi. Thresholds: config/manual_overrides.json -> "generic_watch_form".
Approved manual watch/keep segments are never gated here.

Game segments: bt/bets_compact.pkl (weekly refresh; pre-game, held, stake >= $10, settled 0/1 only), keyed by game start.
Prop segments: newest bt/props/rows_* directory (same position method as bt/props/analyze_v2.py), keyed by game date,
games at least 2 days old only (redemption lag; unredeemed held positions count as losses, as in the prop rankings).
Results are cached in v4_cache/form_gate_*.json keyed by data mtime + thresholds + date."""
import os,json,glob,pickle,math,statistics as st,collections,datetime as dt
H=os.path.dirname(os.path.abspath(__file__))
DEFAULT=dict(enabled=True,window_days=21,min_n=20,min_win=0.525,min_roi=0.0,price_lo=0.40,price_hi=0.60)
def settings(cfg):
    s=dict(DEFAULT); s.update((cfg or {}).get("generic_watch_form") or {}); return s
def _summ(rets_wins):
    n=len(rets_wins)
    if not n: return dict(n=0,win=None,roi=None)
    return dict(n=n,win=round(sum(w for _,w in rets_wins)/n,4),roi=round(st.mean(r for r,_ in rets_wins),4))
def passes(f,s):
    return bool(f) and f["n"]>=s["min_n"] and f["win"] is not None and f["win"]>=s["min_win"] and f["roi"]>s["min_roi"]
def _cache(name,key,build):
    p=os.path.join(H,"v4_cache",f"form_gate_{name}.json")
    try:
        c=json.load(open(p))
        if c.get("key")==key: return {tuple(k.split("||")):v for k,v in c["form"].items()}
    except Exception: pass
    form=build()
    json.dump(dict(key=key,form={"||".join(k):v for k,v in form.items()}),open(p,"w"))
    return form
def game_form(cfg,now=None):
    """-> {(wallet, 'league|bet_type'): dict(n, win, roi)} over the window."""
    s=settings(cfg); now=now or dt.datetime.now(dt.timezone.utc); f=os.path.join(H,"bt","bets_compact.pkl")
    if not os.path.exists(f): return {}
    t1=now.timestamp(); t0=t1-s["window_days"]*86400
    key=f'{os.path.getmtime(f)}|{now.date()}|{s["window_days"]}|{s["price_lo"]}|{s["price_hi"]}'
    def build():
        B=pickle.load(open(f,"rb")); I={k:i for i,k in enumerate(B["K"])}; g=collections.defaultdict(list)
        for r in B["rows"]:
            gst,first,res,e=r[I["gst"]],r[I["first"]],r[I["res"]],r[I["entry"]]
            if not gst or not (t0<=gst<t1) or res not in (0.0,1.0) or not e or not first or first>=gst: continue
            if r[I["stake"]]<10 or (r[I["sold_frac"]] or 0)>=0.1 or not (s["price_lo"]<=e<=s["price_hi"]): continue
            g[(r[I["w"]],f'{r[I["league"]]}|{r[I["type"]]}')].append((res/e-1,res==1.0))
        return {k:_summ(v) for k,v in g.items()}
    return _cache("games",key,build)
def prop_form(cfg,now=None):
    """-> {(wallet, league, prop_type)} and {(wallet, league, 'ALL')}: dict(n, win, roi) over the window."""
    s=settings(cfg); now=now or dt.datetime.now(dt.timezone.utc)
    dated=sorted(x for x in glob.glob(os.path.join(H,"bt","props","rows_20*")) if os.path.isdir(x))
    anyd=[x for x in glob.glob(os.path.join(H,"bt","props","rows*")) if os.path.isdir(x)]
    if not (dated or anyd): return {}
    d=dated[-1] if dated else max(anyd,key=os.path.getmtime)
    today=now.date(); lo=(today-dt.timedelta(days=s["window_days"])).isoformat(); hi=(today-dt.timedelta(days=2)).isoformat()
    key=f'{d}|{os.path.getmtime(d)}|{today}|{s["window_days"]}|{s["price_lo"]}|{s["price_hi"]}'
    def build():
        src=open(os.path.join(H,"bt","props","analyze_v2.py")).read().split("def stats")[0]
        src=src.replace('H=os.path.dirname(os.path.abspath(__file__)); os.chdir(H)','').replace('NAMES=json.load(open("../cache/names.json"))','NAMES={}')
        src=src.replace('RK=json.load(open("../../v4_cache/rankings.json"))','RK={"rows":[]}').replace('if os.path.exists("extra_candidates.json"):','if False:')
        ns={}; exec(compile(src,"analyze_v2_positions","exec"),ns)
        g=collections.defaultdict(list)
        for fp in glob.glob(os.path.join(d,"*.pkl")):
            w=os.path.basename(fp)[:-4]; D=pickle.load(open(fp,"rb"))
            if not D.get("rows"): continue
            for p in ns["positions"](D)[0]:
                if not (lo<=p["date"]<=hi) or p["two"] or p["stake"]<10 or not p["entry"] or not (s["price_lo"]<=p["entry"]<=s["price_hi"]): continue
                x=(p["pnl"]/p["stake"],p["pnl"]>0)
                g[(w,p["lg"],p["pt"])].append(x); g[(w,p["lg"],"ALL")].append(x)
        return {k:_summ(v) for k,v in g.items()}
    out=_cache("props",key,build)
    return out
