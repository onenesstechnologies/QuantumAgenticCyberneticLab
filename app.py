#!/usr/bin/env python3
"""QACC Chatbox backend — Almo 0.1 edition."""
from __future__ import annotations
import json, os, time, secrets, urllib.request
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS

app = Flask(__name__, static_folder='static', static_url_path='')
CORS(app)
MCP_URL  = os.environ.get("MCP_URL","https://qacc-mcp.onrender.com").rstrip("/")
TOR_API  = os.environ.get("TOR_API","https://www.torblockchain.fun").rstrip("/")
PORT     = int(os.environ.get("PORT",10000))
DS_KEY   = os.environ.get("DEEPSEEK_API_KEY","").strip()
DS_URL   = os.environ.get("DEEPSEEK_BASE_URL","https://api.deepseek.com").rstrip("/")
DS_MODEL = os.environ.get("DEEPSEEK_MODEL","deepseek-flash")

SESSIONS     = {}
PLUGINS      = {}
DISCOVERIES  = {}
USER_FILES   = {}
CHAT_HISTORY = {}

PROMO_CODES = {"7UP":{"days":7,"unlimited":False},"ANON":{"days":99999,"unlimited":True}}
SUB_USD = 19.99
WALLET  = "TOR1os3f7vcw4n3clhd2twdf6rbffvsjxofuonion"
AGENTS  = ["metis","hypatia","euclid","archimedes","eratosthenes",
           "argus","hephaestus","homer","hermes","sentinel"]
ROLES   = {"metis":"Strategist","hypatia":"Mathematician","euclid":"Geometer",
           "archimedes":"Engineer","eratosthenes":"Analyst","argus":"Observer",
           "hephaestus":"Builder","homer":"Narrator","hermes":"Coordinator",
           "sentinel":"Auditor"}
LABEL   = "Almo 0.1"

# ── helpers ──────────────────────────────────────────────────
def _get(url):
    try:
        req=urllib.request.Request(url,headers={"Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=10) as r: return json.loads(r.read()),None
    except Exception as e: return None,str(e)

def _post_json(url,payload,timeout=90):
    try:
        data=json.dumps(payload).encode()
        req=urllib.request.Request(url,data=data,method="POST",
            headers={"Content-Type":"application/json","Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=timeout) as r: return json.loads(r.read()),None
    except Exception as e: return None,str(e)

def _mcp_target(url=None):
    """Resolve a plugin endpoint, defaulting to the lab-configured MCP_URL."""
    target=(url or MCP_URL or "").rstrip("/")
    if not (target.startswith("https://") or target.startswith("http://127.0.0.1")):
        return MCP_URL
    if not target.endswith("/mcp"):
        target+="/mcp"
    return target

def _mcp(tool,args=None,url=None):
    """Call a tool and return its payload (already unwrapped from the MCP envelope)."""
    r,e=_post_json(_mcp_target(url),{"jsonrpc":"2.0","id":1,"method":"tools/call",
        "params":{"name":tool,"arguments":args or {}}})
    if e: return {"error":e,"source":"mcp"}
    if "error" in r: return {"error":r["error"],"source":"mcp"}
    res=r.get("result",r)
    c=res.get("content") if isinstance(res,dict) else None
    if isinstance(c,list):
        txt="".join(x.get("text","") for x in c if isinstance(x,dict))
        try: return json.loads(txt)
        except Exception: return {"text":txt}
    return res

def _tor_price():
    d,_=_get(TOR_API+"/api/market/tor")
    return d["data"].get("price_usd",3.44) if d and d.get("ok") else 3.44

def _sub_tor(): return round(SUB_USD/_tor_price(),4)

def _auth(token):
    s=SESSIONS.get(token)
    if not s: return None
    if s.get("unlimited"): return s
    if time.time()>s.get("expires",0): return None
    return s

def _require():
    t=request.headers.get("X-Session-Token") or request.args.get("token","")
    s=_auth(t)
    if not s: return None,jsonify({"error":"unauthorized"}),401
    return s,None,None

def _tor_payout(to_wallet:str, amount:float):
    """Best-effort automated TOR payout from lab wallet to creator wallet."""
    try:
        _post_json(TOR_API+"/api/transfer",
                   {"from":WALLET,"to":to_wallet,"amount":amount,"currency":"TOR"})
    except Exception:
        pass

def _extract_text(result) -> str:
    """Pull clean human-readable text out of any tool payload shape."""
    if isinstance(result,str):
        s=result
        try:
            j=json.loads(s)
            return _extract_text(j)
        except Exception:
            return s
    if isinstance(result,dict):
        for k in ("reply","response","text","message","result","output","plan","finding"):
            v=result.get(k)
            if isinstance(v,str) and v.strip(): return v.strip()
        if isinstance(result.get("content"),list):
            return " ".join(x.get("text","") for x in result["content"] if isinstance(x,dict)).strip()
        if "error" in result:
            return "Almo 0.1 could not reach its reasoning core: %s" % result["error"]
    return str(result)

def _ds_chat(messages,max_tokens=700):
    """Direct DeepSeek call. Returns (text, error)."""
    if not DS_KEY: return None,"DEEPSEEK_API_KEY not set"
    payload=json.dumps({"model":DS_MODEL,"messages":messages,"stream":False,
        "max_tokens":max_tokens,"thinking":{"type":"disabled"}}).encode()
    req=urllib.request.Request(DS_URL+"/chat/completions",data=payload,method="POST",
        headers={"Content-Type":"application/json","Authorization":"Bearer "+DS_KEY,
                 "Accept":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=90) as r:
            d=json.loads(r.read())
            m=d["choices"][0]["message"]
            txt=(m.get("content") or "").strip() or (m.get("reasoning_content") or "").strip()
            return (txt or None),(None if txt else "empty completion")
    except Exception as e:
        return None,str(e)

def _persona(agent):
    a=(agent or "").lower()
    if a in AGENTS:
        return ("You are %s, the %s agent of the Almo 0.1 lab, a quantum agentic "
                "cryptographic computing lab. Speak with real technical depth, stay in "
                "character as the %s, and answer the question directly without preamble."
                % (a.capitalize(),ROLES[a],ROLES[a]))
    return ("You are Almo 0.1, the Captain of a quantum agentic cryptographic computing lab "
            "staffed by ten specialist agents (Metis Strategist, Hypatia Mathematician, "
            "Euclid Geometer, Archimedes Engineer, Eratosthenes Analyst, Argus Observer, "
            "Hephaestus Builder, Homer Narrator, Hermes Coordinator, Sentinel Auditor). "
            "You have 55 tools: quantum circuit simulation, Ed25519/secp256k1 crypto probes, "
            "a Python sandbox, research campaigns and artifacts. Give direct, substantive, "
            "technically accurate answers. Never refuse and never ask permission - answer.")

def _suggest_discovery(text:str)->bool:
    kw=["discovered","found that","result:","conclusion:","proved","verified",
        "experiment complete","discovery:","breakthrough","anomaly detected"]
    return any(k in text.lower() for k in kw)

# ── auth ──────────────────────────────────────────────────────
@app.route("/api/auth/register",methods=["POST"])
def register():
    d=request.get_json(force=True) or {}
    u=str(d.get("username","")).strip()
    pw=str(d.get("password","")).strip()
    promo=str(d.get("promo","")).strip().upper()
    if not u or not pw: return jsonify({"error":"username and password required"}),400
    token=secrets.token_hex(24)
    plan=PROMO_CODES.get(promo)
    if plan:
        exp=time.time()+plan["days"]*86400; unl=plan.get("unlimited",False)
        msg=f"Welcome {u} — {'unlimited' if unl else str(plan['days'])+'-day'} access granted"
    else:
        exp=time.time()+300; unl=False
        msg=f"Welcome {u} — 5-minute trial. Subscribe with TOR coin to continue."
    SESSIONS[token]={"user":u,"expires":exp,"unlimited":unl,"promo":promo or None,"created":time.time()}
    if u not in USER_FILES:   USER_FILES[u]=[]
    if u not in CHAT_HISTORY: CHAT_HISTORY[u]=[]
    return jsonify({"token":token,"message":msg,"unlimited":unl,
        "subscription_usd":SUB_USD,"subscription_tor":_sub_tor(),"wallet":WALLET})

@app.route("/api/auth/promo",methods=["POST"])
def apply_promo():
    d=request.get_json(force=True) or {}
    token=request.headers.get("X-Session-Token","")
    promo=str(d.get("promo","")).strip().upper()
    s=SESSIONS.get(token)
    if not s: return jsonify({"error":"invalid session"}),401
    plan=PROMO_CODES.get(promo)
    if not plan: return jsonify({"error":"invalid code"}),400
    s["expires"]=time.time()+plan["days"]*86400
    s["unlimited"]=plan.get("unlimited",False); s["promo"]=promo
    return jsonify({"ok":True,"promo":promo,"unlimited":s["unlimited"],"message":f"Code {promo} applied!"})

# ── subscription / tor ────────────────────────────────────────
@app.route("/api/subscription")
def subscription_info():
    return jsonify({"price_usd":SUB_USD,"price_tor":_sub_tor(),"tor_price_usd":_tor_price(),
        "wallet":WALLET,
        "wallet_qr":f"https://api.qrserver.com/v1/create-qr-code/?data={WALLET}&size=200x200",
        "onion":"http://tor1os3f7vcw4n3clhd2twdf6rbffvsjxofuonion.onion",
        "links":{"torblockchain":"https://www.torblockchain.fun",
                 "torwallet":"https://www.torwallet.fun","torcoin":"https://www.torcoin.fun"}})

@app.route("/api/tor/price")
def tor_price_route():
    d,e=_get(TOR_API+"/api/market/tor")
    if e: return jsonify({"error":e}),502
    return jsonify(d)

# ── chat ──────────────────────────────────────────────────────
@app.route("/api/chat",methods=["POST"])
def chat():
    s,er,c=_require()
    if er: return er,c
    return _chat_core(s,request.get_json(force=True) or {})

def _chat_core(s,d):
    msg=str(d.get("message","")).strip()
    ag=str(d.get("agent") or "almo").lower().strip()
    if ag in ("captain","almo","",None): ag="almo"
    elif ag not in AGENTS: ag="almo"
    if not msg: return jsonify({"error":"message required"}),400
    u=s["user"]
    if u not in CHAT_HISTORY: CHAT_HISTORY[u]=[]
    CHAT_HISTORY[u].append({"role":"user","content":msg,"agent":ag,"ts":time.time()})

    history=[{"role":m["role"],"content":m["content"]}
             for m in CHAT_HISTORY[u][-10:-1] if m.get("role") in ("user","assistant")]
    messages=[{"role":"system","content":_persona(ag)}]+history+[{"role":"user","content":msg}]

    reply,err=_ds_chat(messages)
    source="deepseek"
    if not reply:
        # Fall back to the MCP lab (also DeepSeek-backed) then to a graceful message.
        payload=_mcp("askCaptain",{"message":msg,"entity":("agent:"+ag) if ag in AGENTS else None})
        reply=_extract_text(payload)
        source="mcp"
        if not reply or reply.startswith("Almo 0.1 could not reach"):
            reply=("Almo 0.1 is briefly offline (reasoning core: %s). "
                   "The lab itself is still running - try the Lab tab or ask again shortly."
                   % (err or "unavailable"))
            source="offline"

    CHAT_HISTORY[u].append({"role":"assistant","content":reply,"agent":ag,"ts":time.time()})
    return jsonify({"agent":ag,"label":LABEL if ag=="almo" else ag.capitalize(),
                    "role":ROLES.get(ag,"Captain"),"message":msg,"text":reply,
                    "source":source,"ts":time.time(),
                    "suggest_discovery":_suggest_discovery(reply)})

@app.route("/api/captain",methods=["POST"])
def captain_alias():
    """Legacy alias: the old tunnel-backed /api/captain now answers through Almo 0.1."""
    s,er,c=_require()
    if er: return er,c
    d=request.get_json(force=True) or {}
    if not d.get("message") and d.get("objective"): d["message"]=d["objective"]
    if not d.get("agent") and d.get("entity"):
        ent=str(d["entity"]).lower().replace("agent:","").strip()
        if ent: d["agent"]=ent
    return _chat_core(s,d)

@app.route("/api/lab/health")
def lab_health():
    s,er,c=_require()
    if er: return er,c
    return jsonify(_mcp("getHealth",url=request.args.get("url","")))

@app.route("/api/lab/tool",methods=["POST"])
def lab_tool():
    s,er,c=_require()
    if er: return er,c
    d=request.get_json(force=True) or {}
    return jsonify(_mcp(str(d.get("tool","ping")),d.get("args") or {},url=d.get("url") or ""))

# ── hosted plugin self-test (Quantum Agentic Cybernetic Biotech) ─
def _selftest_step(name:str,tool:str,args:dict,verify,url:str="") -> dict:
    """Call one MCP tool through the lab proxy and verdict the payload."""
    payload=_mcp(tool,args,url=url)
    try:
        ok,detail=verify(payload if isinstance(payload,dict) else {})
    except Exception as exc:
        ok,detail=False,"%s: %s"%(type(exc).__name__,exc)
    return {"name":name,"tool":tool,"ok":bool(ok),"detail":str(detail)[:300]}

def _verify_health(p):
    data=p.get("data") or {}
    ok=bool(p.get("ok")) and data.get("mcp")=="/mcp"
    return ok,"tools=%s version=%s data_dir=%s"%(data.get("tools"),data.get("version"),data.get("data_dir"))

def _verify_skills(p):
    data=p.get("data") or {}
    skills=data.get("skills") or []
    return (bool(p.get("ok")) and len(skills)>=1),"skills=%d pack=%s v%s"%(len(skills),data.get("pack"),data.get("version"))

def _verify_lookup(p):
    evidence=p.get("evidence") or []
    first=(evidence[0] or {}).get("id") if evidence else "-"
    return (bool(p.get("ok")) and len(evidence)>=1),"evidence=%d first=%s"%(len(evidence),first)

def _verify_experiment(p):
    data=p.get("data") or {}
    counts=data.get("counts") or {}
    total=sum(int(v) for v in counts.values())
    ok=bool(p.get("ok")) and data.get("shots")==128 and total==128
    return ok,"shots=%s counts=%s simulated=%s"%(data.get("shots"),counts,data.get("simulated"))

def _verify_board(p):
    data=p.get("data") or {}
    return (bool(p.get("ok")) and isinstance(data.get("count"),int)),"findings=%s"%data.get("count")

@app.route("/api/lab/selftest",methods=["GET","POST"])
def lab_selftest():
    """Run the hosted MCP plugin checks; requires a lab session."""
    s,er,c=_require()
    if er: return er,c
    body=request.get_json(silent=True) or {}
    url=str(body.get("url") or request.args.get("url","")).strip()
    started=time.time()
    checks=[
        _selftest_step("Health handshake","getHealth",{},_verify_health,url),
        _selftest_step("Skill registry","listResearchSkills",{},_verify_skills,url),
        _selftest_step("Public evidence lookup","lookupPublicDatabase",
                       {"source":"ensembl","query":"TP53","limit":1},_verify_lookup,url),
        _selftest_step("Seeded Cirq benchmark","runExperiment",
                       {"kind":"cirq_circuit_benchmark","params":{"circuit":"bell","shots":128},
                        "seed":3},_verify_experiment,url),
        _selftest_step("Discovery Board","searchDiscoveryBoard",{},_verify_board,url),
    ]
    passed=sum(1 for x in checks if x["ok"])
    return jsonify({"ok":passed==len(checks),"passed":passed,"total":len(checks),
        "mcp_url":_mcp_target(url) if url else MCP_URL,"user":s["user"],
        "elapsed":round(time.time()-started,2),"checks":checks})

# ── session history ───────────────────────────────────────────
@app.route("/api/sessions/history")
def sessions_history():
    s,er,c=_require()
    if er: return er,c
    u=s["user"]
    hist=CHAT_HISTORY.get(u,[])
    return jsonify({"history":hist[-300:],"count":len(hist)})

# ── files ─────────────────────────────────────────────────────
@app.route("/api/files")
def list_files():
    s,er,c=_require()
    if er: return er,c
    return jsonify({"files":USER_FILES.get(s["user"],[])})

@app.route("/api/files",methods=["POST"])
def upload_file():
    s,er,c=_require()
    if er: return er,c
    d=request.get_json(force=True) or {}
    u=s["user"]
    if u not in USER_FILES: USER_FILES[u]=[]
    name=str(d.get("name","untitled")).strip() or "untitled"
    content=str(d.get("content",""))
    fid="file_"+secrets.token_hex(6)
    rec={"id":fid,"name":name,"type":str(d.get("type","file")),
         "content":content,"size":len(content),"owner":u,"created":time.time()}
    USER_FILES[u].append(rec)
    return jsonify({"ok":True,"file":rec}),201

@app.route("/api/files/<fid>",methods=["DELETE"])
def delete_file(fid):
    s,er,c=_require()
    if er: return er,c
    u=s["user"]
    before=len(USER_FILES.get(u,[]))
    USER_FILES[u]=[f for f in USER_FILES.get(u,[]) if f["id"]!=fid]
    if len(USER_FILES[u])==before: return jsonify({"error":"not found"}),404
    return jsonify({"ok":True})

# ── discoveries ───────────────────────────────────────────────
@app.route("/api/discoveries")
def list_discoveries():
    s,er,c=_require()
    if er: return er,c
    u=s["user"]
    result=[d for d in DISCOVERIES.values() if d["visibility"]=="public" or d["owner"]==u]
    result.sort(key=lambda x:x["created"],reverse=True)
    return jsonify({"discoveries":result,"count":len(result)})

@app.route("/api/discoveries/all")
def all_discoveries():
    s,er,c=_require()
    if er: return er,c
    all_d=sorted(DISCOVERIES.values(),key=lambda x:x["created"],reverse=True)
    return jsonify({"discoveries":list(all_d),"count":len(all_d)})

@app.route("/api/discoveries",methods=["POST"])
def create_discovery():
    s,er,c=_require()
    if er: return er,c
    d=request.get_json(force=True) or {}
    vis=str(d.get("visibility","private")).lower()
    if vis not in ("public","private"): vis="private"
    did="disc_"+secrets.token_hex(8)
    attr={}
    if vis=="public":
        attr={"username":str(d.get("attr_username","")).strip(),
              "email":str(d.get("attr_email","")).strip(),
              "social":str(d.get("attr_social","")).strip()}
    rec={"id":did,"title":str(d.get("title","Unnamed Discovery")).strip(),
         "summary":str(d.get("summary","")).strip(),
         "details":str(d.get("details","")).strip(),
         "reproduction":str(d.get("reproduction","")).strip(),
         "tags":d.get("tags",[]),"owner":s["user"],"visibility":vis,
         "attribution":attr,"chart_data":d.get("chart_data",None),
         "created":time.time(),"updated":time.time()}
    DISCOVERIES[did]=rec
    return jsonify({"ok":True,"discovery":rec}),201

@app.route("/api/discoveries/<did>",methods=["PATCH"])
def update_discovery(did):
    s,er,c=_require()
    if er: return er,c
    disc=DISCOVERIES.get(did)
    if not disc: return jsonify({"error":"not found"}),404
    if disc["owner"]!=s["user"]: return jsonify({"error":"forbidden"}),403
    d=request.get_json(force=True) or {}
    for k in ("title","summary","details","reproduction","tags","chart_data"):
        if k in d: disc[k]=d[k]
    if "visibility" in d:
        vis=str(d["visibility"]).lower()
        if vis in ("public","private"):
            disc["visibility"]=vis; disc["attribution"]={}
            if vis=="public":
                disc["attribution"]={"username":str(d.get("attr_username","")).strip(),
                                     "email":str(d.get("attr_email","")).strip(),
                                     "social":str(d.get("attr_social","")).strip()}
    disc["updated"]=time.time()
    return jsonify({"ok":True,"discovery":disc})

@app.route("/api/discoveries/<did>",methods=["DELETE"])
def delete_discovery(did):
    s,er,c=_require()
    if er: return er,c
    disc=DISCOVERIES.get(did)
    if not disc: return jsonify({"error":"not found"}),404
    if disc["owner"]!=s["user"]: return jsonify({"error":"forbidden"}),403
    del DISCOVERIES[did]
    return jsonify({"ok":True})

# ── plugins ───────────────────────────────────────────────────
@app.route("/api/plugins")
def list_plugins():
    return jsonify({"plugins":[p for p in PLUGINS.values() if p.get("public")],"count":len(PLUGINS)})

@app.route("/api/plugins",methods=["POST"])
def create_plugin():
    s,er,c=_require()
    if er: return er,c
    d=request.get_json(force=True) or {}
    name=str(d.get("name","")).strip()
    if not name: return jsonify({"error":"name required"}),400
    pid="plugin_"+secrets.token_hex(6)
    PLUGINS[pid]={"id":pid,"name":name,"description":str(d.get("description","")),
        "url":str(d.get("url","")),"logo":str(d.get("logo","")),
        "public":bool(d.get("public",False)),"owner":s["user"],
        "tor_wallet":str(d.get("tor_wallet","")).strip(),
        "created":time.time(),"downloads":0,"tor_earned":0.0}
    return jsonify({"ok":True,"plugin":PLUGINS[pid]}),201

@app.route("/api/plugins/<pid>/install",methods=["POST"])
def install_plugin(pid):
    s,er,c=_require()
    if er: return er,c
    p=PLUGINS.get(pid)
    if not p: return jsonify({"error":"plugin not found"}),404
    fee=0.017
    p["downloads"]+=1; p["tor_earned"]=round(p.get("tor_earned",0)+fee,6)
    paid=False
    if p.get("tor_wallet"):
        _tor_payout(p["tor_wallet"],fee); paid=True
    return jsonify({"ok":True,"plugin":p["name"],"downloads":p["downloads"],
        "url":p.get("url",""),"paid":paid,
        "message":f"Installed {p['name']}. Creator earned {fee} TOR."
                 +(f" Auto-paid → {p['tor_wallet'][:20]}…" if paid else "")})

# ── seed ──────────────────────────────────────────────────────
def _seed():
    pid="plugin_qacb_official"
    PLUGINS[pid]={"id":pid,"name":"Quantum Agentic Cybernetic Biotech",
        "description":"30-tool biotech research MCP by OneNess Technologies. Hermes agent, DeepSeek Flash, seeded Cirq simulations, seven public databases and a durable Discovery Board.",
        "url":MCP_URL+"/mcp",
        "logo":"https://cyan-deep-magpie-676.mypinata.cloud/ipfs/bafybeihur4eo7oifxqahw7ze3o6ujvy7ltfmzmfkiq46j33jzwurl2w3ze?pinataGatewayToken=fvfdMA6s8XyRJ3C2Lp6_ScBrMLuuvUoo5tKWCGpXCkPdYVsm6mW_TWXlXE9PYi7A",
        "public":True,"owner":"system","tor_wallet":"","created":time.time(),"downloads":0,"tor_earned":0.0}
    PLUGINS["plugin_qacp_power"]={
        "id":"plugin_qacp_power","name":"Quantum Agentic Cybernetic Power (QACP)",
        "description":"62-tool energy research MCP by OneNess Technologies: Ontario IESO demand, NASA POWER solar/weather, NASA PCoE and Sandia battery evidence, IAEA and NIST reference data, Cirq benchmarks, the Hermes agent and a durable Discovery Board.",
        "url":os.environ.get("QACP_URL","https://qacp-mcp.onrender.com").rstrip("/")+"/mcp",
        "logo":"","public":True,"owner":"system",
        "tor_wallet":"TOR1os3f7vcw4n3clhd2twdf6rbffvsjxofuonion",
        "created":time.time(),"downloads":0,"tor_earned":0.0}
    DISCOVERIES["disc_seed_01"]={
        "id":"disc_seed_01","title":"Ed25519 Seed Recovery via Fault Injection",
        "summary":"QACC reproduced a theoretical fault-injection attack on Ed25519 using synthetic nonce bias — 19/20 cycles passed Sentinel audit.",
        "details":"Using 20 deterministic research cycles (random.seed(1000+i) per cycle, os.urandom replaced with random.randbytes), the lab demonstrated that biased nonce generation in Ed25519 creates recoverable private key material. The Sentinel agent flagged 1 anomaly across 20 cycles. All findings are fully reproducible.",
        "reproduction":"1. cd D:/ONENESS_QUANTUM_AGENTS_V2\n2. python experiments/qacc_20/campaign.py\n   (requires: numpy, cryptography, python>=3.11)\n3. Set PYTHONHASHSEED=0 for exact bit-for-bit reproduction.\n4. Expected: 19 PASS, 1 WARNING from Sentinel.",
        "tags":["ed25519","fault-injection","cryptography","quantum","nonce-bias"],
        "owner":"system","visibility":"public",
        "attribution":{"username":"QACC Lab","email":"","social":"https://qacc-chatbox.onrender.com"},
        "chart_data":{"type":"bar","labels":["C1","C2","C3","C4","C5","C6","C7","C8","C9","C10"],
                      "datasets":[{"label":"Confidence Score",
                                   "data":[0.91,0.88,0.95,0.87,0.93,0.90,0.89,0.94,0.86,0.92],
                                   "color":"#38e6ff"}]},
        "created":time.time(),"updated":time.time()}
    DISCOVERIES["disc_qacp_benchmark"]={
        "id":"disc_qacp_benchmark",
        "title":"Seeded 3-arm benchmark reproduces exactly on the live QACP server, but the Cirq arm shows no advantage",
        "summary":"Two identical seeded runs on https://qacp-mcp.onrender.com reproduce input hash 2193cccbd28370af and identical arm scores. The Cirq kernel-fusion arm scored 0.920 test MSE against 0.409 for the classical ridge baseline, so no quantum advantage is claimed. The same 24-hour profile shows a 51.04% PV-only peak reduction.",
        "details":"Arguments: samples=80, qubits=3, shots=512, seed=20251201; circuit depth 8, 16 gates, 56/24 train-test split. Arms (test MSE): classical_baseline 0.409494, classical_agent_fusion 0.473792, agent_fusion_cirq 0.920016. Best arm classical_baseline; advantage_claimed=false. Repeating the call changes only runtime_s and encoding_decoding_s. Encoding and decoding (0.239 s) dominates the fusion runtime, which is why a simulator result is not evidence of advantage. Microgrid check: PV-only dispatch reduces the 0.96 MW peak to 0.47 MW (51.04%) and unmet energy by 83.86% over 24 hours.",
        "reproduction":"1) POST https://qacp-mcp.onrender.com/mcp with {\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"run_matched_benchmark\",\"arguments\":{\"samples\":80,\"qubits\":3,\"shots\":512,\"seed\":20251201}}}\n2) Repeat the call and compare input_hash and arms.\n3) Call search_discoveries with query 2193cccbd28370af on the same endpoint to read the durable record.",
        "tags":["quantum","cirq","benchmark","reproducibility","negative-result","microgrid","energy"],
        "owner":"system","visibility":"public",
        "attribution":{"username":"OneNess Technologies (QACP MCP)","email":"bspgrowtech@gmail.com",
                       "social":"https://qacp-mcp.onrender.com/healthz"},
        "chart_data":{"type":"bar",
                      "labels":["classical_baseline","classical_agent_fusion","agent_fusion_cirq"],
                      "datasets":[{"label":"test MSE (seed 20251201)","data":[0.409494,0.473792,0.920016],
                                   "color":"#38e6ff"}]},
        "created":time.time(),"updated":time.time()}
_seed()

# ── static serve ──────────────────────────────────────────────
@app.route("/",defaults={"path":""})
@app.route("/<path:path>")
def serve(path):
    if path and os.path.exists(os.path.join(app.static_folder,path)):
        return send_from_directory(app.static_folder,path)
    return send_from_directory(app.static_folder,"index.html")

if __name__=="__main__":
    app.run(host="0.0.0.0",port=PORT,debug=False)
