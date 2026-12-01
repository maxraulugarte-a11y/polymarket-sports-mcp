"""Post approved v4 picks as RESTING (maker, fee-free) limit orders on Polymarket US.

DRY RUN BY DEFAULT: only calls orders.preview. Pass --live to actually create orders; the agent must only do that
after the user approved each specific pick and stake.

Input: JSON list (a file path or an inline JSON string). Each item is a v4 pick (from v4_cache/candidates_v4.json) or:
  {"us_market": "aec-nfl-...", "us_intent": "ORDER_INTENT_BUY_LONG"|"ORDER_INTENT_BUY_SHORT", "rest_price": 0.48,
   "stake": 5, "expect": "Bears", "gst": <kickoff unix ts, optional>}
rest_price is OUR side's price (BUY_SHORT is sent as 1 - rest_price in LONG terms). Price is floored to the market tick and
kept strictly below the current ask (post-only: participateDontInitiate=true, so it can never take liquidity / pay the fee).
Time in force: GOOD_TILL_DATE expiring LEAD minutes before kickoff when gst is known, else GOOD_TILL_CANCEL
(then run cancel_unfilled.py before kickoff).
2026-12-01 (user-approved review): every pick MUST carry source_wallet, source_segment, source_x_median and source_entry
(the copied wallet's own entry); picks missing any are REFUSED. Picks in config blocked_leagues (esports) are refused, and so
are picks whose current ask is more than execution.max_drift_c (3c) above source_entry. Rest price is capped at
min(source_entry, ask - 1c). Each order created with --live is appended to logs/pick_log.jsonl (source fields, price,
stake, qty, market; NO order IDs, NO account data). Dry runs never write the log.
Usage: python place_resting.py picks.json [--live] [--lead 5]
"""
import os,sys,json,math,re,time,datetime as dt
from polymarket_us import PolymarketUS
args=[a for a in sys.argv[1:] if not a.startswith("--")]; LIVE="--live" in sys.argv
LEAD=int(sys.argv[sys.argv.index("--lead")+1]) if "--lead" in sys.argv else 5
if "--lead" in sys.argv: args=[a for a in args if a!=str(LEAD)]
raw=args[0]; picks=json.load(open(raw)) if os.path.exists(raw) else json.loads(raw)
if isinstance(picks,dict) and "picks" in picks: picks=[p for p in picks["picks"] if "skip" not in p and p.get("within_cap",True)]
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import overrides as OV
CFG=OV.load_cfg(); BLOCK=OV.blocked(CFG); EXE=OV.execution(CFG)
MAXDRIFT=float(EXE["max_drift_c"])/100; UNDER=float(EXE["rest_under_ask_c"])/100
REQUIRED=("source_wallet","source_segment","source_x_median","source_entry")
LOG=os.path.join(os.path.dirname(os.path.abspath(__file__)),"logs","pick_log.jsonl")
def log_pick(p,m,intent,out,qty,rest,stake,req):
    os.makedirs(os.path.dirname(LOG),exist_ok=True)
    rec=dict(logged_at=dt.datetime.now(dt.timezone.utc).isoformat(),us_market=m,us_intent=intent,outcome=out,title=p.get("title"),
             rest_price=rest,qty=qty,cost=round(qty*rest,2),stake=stake,tif=req.get("tif"),good_till=req.get("goodTillTime"),gst=p.get("gst"),
             tier=p.get("tier"),special_rule=p.get("special_rule"),conflict_decision=p.get("conflict_decision"),
             **{k:p.get(k) for k in ("source_wallet","source_name","source_segment","source_tier","source_manual","source_x_median","source_stake","source_entry")})
    with open(LOG,"a") as f: f.write(json.dumps(rec)+"\n")   # no order IDs / account data by design
c=PolymarketUS(key_id=os.environ["POLYMARKET_KEY_ID"],secret_key=os.environ["POLYMARKET_SECRET_KEY"])
def tick_of(m):
    try:
        ev=c.events.retrieve_by_slug(m.split("-",1)[1].split("-neg-")[0].split("-pos-")[0].split("-total-")[0])["event"]
        for x in ev.get("markets",[]):
            if x.get("slug")==m: return float(x.get("orderPriceMinTickSize") or 0.001),x
    except Exception: pass
    return 0.001,None
print("MODE:", "LIVE (creating orders)" if LIVE else "DRY RUN (preview only)")
for p in picks:
    m=p.get("us_market") or "?"
    miss=[k for k in REQUIRED if p.get(k) in (None,"")]
    if miss: print(m,"REFUSED: missing source field(s)",",".join(miss)); continue
    if any(x in BLOCK for x in m.lower().split("-")[1:2]) or str(p.get("source_segment","")).split("|")[0].lower() in BLOCK:
        print(m,"REFUSED: blocked league"); continue
    se=float(p["source_entry"])
    m=p["us_market"]; intent=p["us_intent"]; want=float(p["rest_price"]); stake=float(p.get("stake",5)); exp=p.get("expect") or p.get("us_label") or p.get("outcome") or ""
    tick,mk=tick_of(m)
    b=c.markets.bbo(m)["marketData"]
    if intent.endswith("LONG"): ask=float(b["bestAsk"]["value"]) if b.get("bestAsk") else None
    else: ask=1-float(b["bestBid"]["value"]) if b.get("bestBid") else None
    if ask is None: print(m,"SKIP: no ask"); continue
    if ask-se>MAXDRIFT+1e-9: print(m,f"SKIP: drift, ask {ask:.3f} is {(ask-se)*100:.1f}c above source entry {se:.3f} (max {MAXDRIFT*100:.0f}c)"); continue
    want=min(want,se,ask-max(UNDER,tick))
    rest=math.floor(want/tick+1e-9)*tick
    if ask is not None and rest>=ask-1e-9: rest=math.floor((ask-tick)/tick+1e-9)*tick     # stay maker
    rest=round(rest,4); qty=max(1,int(stake/rest)); px=rest if intent.endswith("LONG") else round(1-rest,4)
    req=dict(marketSlug=m,intent=intent,type="ORDER_TYPE_LIMIT",price={"value":f"{px}","currency":"USD"},quantity=qty,participateDontInitiate=True)
    gst=p.get("gst") or (dt.datetime.fromisoformat(mk["gameStartTime"].replace("Z","+00:00")).timestamp() if mk and mk.get("gameStartTime") else None)
    if not gst and p.get("good_till"):   # prop_scan picks carry good_till (kickoff - 5 min), not gst
        try: gst=dt.datetime.fromisoformat(str(p["good_till"]).replace("Z","+00:00")).timestamp()+5*60
        except Exception: pass
    if gst:
        if gst-LEAD*60<=time.time(): print(m,"SKIP: kickoff too close"); continue
        req.update(tif="TIME_IN_FORCE_GOOD_TILL_DATE",goodTillTime=dt.datetime.fromtimestamp(gst-LEAD*60,dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    else: req["tif"]="TIME_IN_FORCE_GOOD_TILL_CANCEL"
    o=c.orders.preview({"request":req})["order"]; out=o.get("marketMetadata",{}).get("outcome")
    def num(x):
        q=re.findall(r"[+-]?\d+(?:\.\d+)?",str(x)); return float(q[-1]) if q else None
    ok=(not exp) or exp.lower() in str(out).lower() or str(out).lower() in exp.lower() or \
       (num(out) is not None and num(exp) is not None and abs(num(out)-num(exp))<1e-6 and re.fullmatch(r"\s*[+-]?\d+(\.\d+)?\s*",str(out)))
    if not ok:
        print(m,"ABORT outcome mismatch: preview says",out,"expected",exp); continue
    print(f'{m} | {out} | src {p.get("source_name") or p["source_wallet"][:10]} {p["source_segment"]} {float(p["source_x_median"]):.2f}x entry {se:.3f} | stake ${stake:.2f} | {qty} @ {rest:.4f} (sent {px} {intent[13:]}) = ${qty*rest:.2f} | ask {None if ask is None else round(ask,4)} | {req["tif"][14:]} {req.get("goodTillTime","")} | preview maker bps {o.get("makerCommissionsBasisPoints")}')
    if LIVE:
        oid=c.orders.create(req)["id"]; time.sleep(1); s=c.orders.retrieve(oid)["order"]
        print("   created",oid,s.get("state"),"filled",s.get("cumQuantity"),"of",qty)
        log_pick(p,m,intent,out,qty,rest,stake,req)
if LIVE:
    print("buyingPower",c.account.balances()["balances"][0]["buyingPower"])
