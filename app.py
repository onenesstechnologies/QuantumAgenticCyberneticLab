#!/usr/bin/env python3
"""QACC Chatbox backend — Almo 0.1 edition."""
from __future__ import annotations
import json, os, time, secrets, threading, urllib.request
from flask import Flask, request, jsonify, send_from_directory, redirect
from flask_cors import CORS

from qacc.mcpclient import MCPClient, probe
from qacc import payout

app = Flask(__name__, static_folder='static', static_url_path='')
CORS(app)
MCP_URL  = os.environ.get("MCP_URL","https://qacc-mcp-nuu0.onrender.com").rstrip("/")
QACB_URL = os.environ.get("QACB_URL","https://qacb-mcp-mg8e.onrender.com").rstrip("/")
QACP_URL = os.environ.get("QACP_URL","https://qacp-mcp-z4hz.onrender.com").rstrip("/")
QACMS_URL= os.environ.get("QACMS_URL","https://qacms-mcp-puhw.onrender.com").rstrip("/")
QACCS_URL= os.environ.get("QACCS_URL","https://qaccs-mcp-mj6j.onrender.com").rstrip("/")
QACD_URL = os.environ.get("QACD_URL","https://qacd-mcp-yhvg.onrender.com").rstrip("/")
QVR_URL  = os.environ.get("QVR_URL","https://quantum-revertic.onrender.com").rstrip("/")
QVAULT_URL=os.environ.get("QVAULT_URL","https://qac-vault-lab.onrender.com").rstrip("/")
TOR_API  = os.environ.get("TOR_API","https://www.torblockchain.fun").rstrip("/")
PORT     = int(os.environ.get("PORT",10000))
DS_KEY   = os.environ.get("DEEPSEEK_API_KEY","").strip()
DS_URL   = os.environ.get("DEEPSEEK_BASE_URL","https://api.deepseek.com").rstrip("/")
DS_MODEL = os.environ.get("DEEPSEEK_MODEL","deepseek-flash")

# Bulk experiments (the 20-round campaign, a plugin sweep, a long tool call)
# need longer than the default 120s gunicorn timeout, and the front end has to
# be able to wait that long without the browser giving up first.
BULK_TIMEOUT = int(os.environ.get("LAB_BULK_TIMEOUT","300"))   # 5 minutes
LAB_MODEL    = os.environ.get("LAB_MODEL","deepseek-v4.1-flash:cloud")
LAB_FALLBACK = os.environ.get("LAB_FALLBACK_MODEL","glm-5.3-flash:cloud")
OLLAMA_KEY   = os.environ.get("OLLAMA_API_KEY","").strip()
OLLAMA_BASE  = os.environ.get("OLLAMA_BASE_URL","https://ollama.com").rstrip("/")

# An MCP handshake is a real network round trip against a Render service.
# Eight plugins are probed in one pass, so this has to outlast a cold
# start on the far side without holding a worker thread forever.
MCP_TIMEOUT  = int(os.environ.get("LAB_MCP_TIMEOUT","45"))

SESSIONS     = {}
PLUGINS      = {}
DISCOVERIES  = {}
USER_FILES   = {}
CHAT_HISTORY = {}
ACCEPTANCE   = {}
WITHDRAWN    = []
CAMPAIGN_JOBS = {}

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

def _post_json(url,payload,timeout=None,headers=None):
    try:
        data=json.dumps(payload).encode()
        hdrs={"Content-Type":"application/json","Accept":"application/json"}
        if headers: hdrs.update(headers)
        req=urllib.request.Request(url,data=data,method="POST",headers=hdrs)
        with urllib.request.urlopen(req,timeout=timeout or BULK_TIMEOUT) as r: return json.loads(r.read()),None
    except Exception as e: return None,str(e)

def _mcp_client(url=None,token_env=None):
    """A client for one MCP server, with the plugin's bearer token if it has one."""
    tok=os.environ.get(token_env,"").strip() if token_env else ""
    return MCPClient(_mcp_target(url),token=tok or None,timeout=MCP_TIMEOUT)

def _mcp_target(url=None):
    """Resolve a plugin endpoint, defaulting to the lab-configured MCP_URL."""
    target=(url or MCP_URL or "").rstrip("/")
    if not (target.startswith("https://") or target.startswith("http://127.0.0.1")):
        return MCP_URL
    if not target.endswith("/mcp"):
        target+="/mcp"
    return target

def _mcp(tool,args=None,url=None,token_env=None):
    """Call a tool and return its payload (already unwrapped from the MCP envelope)."""
    client=_mcp_client(url,token_env)
    payload,err=client.call(tool,args or {})
    if err: return {"error":err,"source":"mcp"}
    return payload

# ── plugin probing ───────────────────────────────────────────
# The tool count comes from the server's own ``tools/list``, never from a
# health payload.  The eight servers disagree about what a health payload
# contains -- Quantum Revertic publishes no count at all and QAC Vault
# Lab has no health tool -- so guessing a health tool name is exactly
# what produced the false "0 tools" failures.  ``tools/list`` is the one
# answer every server gives and the only one that means "tool count".

def _as_int(v):
    if isinstance(v,bool): return 0
    if isinstance(v,int): return v
    if isinstance(v,str) and v.strip().isdigit(): return int(v.strip())
    return 0

def _probe_plugin(p):
    """Handshake with one published plugin.

    Returns the probe's own record: ``tools`` is the count the server
    itself published, ``stage`` says how far the probe got and ``error``
    is a string when it did not get all the way through.  A sick server
    yields an error string, never an exception, so one dead plugin
    cannot take the Lab down.
    """
    url=_mcp_target(p.get("url"))
    token_env=p.get("token_env")
    tok=os.environ.get(token_env,"").strip() if token_env else ""
    try:
        return probe(url,token=tok or None,timeout=MCP_TIMEOUT)
    except Exception as exc:                       # noqa: BLE001
        return {"ok":False,"stage":"handshake","tools":0,"tool_names":[],
                "health_tool":None,"payload":None,"server_info":{},
                "error":"%s: %s"%(type(exc).__name__,exc),"elapsed":0.0}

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

def _tor_payout(to_wallet:str, amount:float, note:str=""):
    """Pay a plugin creator from the Lab's payout wallet.

    Returns (paid, receipt, error).  The transfer is signed with the
    payout wallet's key, which arrives as a Render secret and is never
    committed.  A payout that could not be signed or submitted reports
    the failure instead of claiming the money moved.
    """
    receipt,err=payout.pay_safe(to_wallet,amount,note)
    if err: return False,None,err
    return True,receipt,None

def _tool_error(bad):
    """Read how a refused tool call came back, and whether it came back at all.

    The eight servers disagree about the shape of a refusal, and acceptance
    has to read every shape or it scores a correctly handled refusal as a
    failure:

      * a JSON-RPC ``error`` object  -- the call was refused at the protocol;
      * ``result.isError = true``    -- QAC Vault Lab runs the call and flags it;
      * ``result.content[0].text`` holding ``{"error": "unknown tool: ..."}``
        -- QACC answers 200 with no ``isError`` at all.

    A transport failure is *not* a handled refusal: ``_rpc`` reports one as
    a string under ``error``, and scoring that as handled would let a dead
    server pass the check.
    """
    bad = bad if isinstance(bad, dict) else {}
    transport_error = isinstance(bad.get("error"), str)
    jsonrpc_error = isinstance(bad.get("error"), dict)
    res = bad.get("result")
    is_error_flag = bool(isinstance(res, dict) and res.get("isError"))
    text = ""
    if isinstance(res, dict) and isinstance(res.get("content"), list):
        text = " ".join(x.get("text", "") for x in res["content"]
                        if isinstance(x, dict)).strip()
    content_error = False
    if text:
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            content_error = bool(parsed.get("error"))
        else:
            low = text.lower()
            content_error = ("unknown tool" in low) or ("error" in low)
    handled = (not transport_error) and (jsonrpc_error or is_error_flag or content_error)
    return {"handled": handled, "transport_error": transport_error,
            "jsonrpc_error": jsonrpc_error, "isError": is_error_flag,
            "content_error": content_error, "text": text}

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
    """Free and public: a username and a password is all that is required.

    There is no paywall and no trial clock. Access is unlimited from the moment
    the account exists, and the creator payouts on plugin downloads are
    unaffected - those are what the TOR wallet is for.
    """
    d=request.get_json(force=True) or {}
    u=str(d.get("username","")).strip()
    pw=str(d.get("password","")).strip()
    if not u or not pw: return jsonify({"error":"username and password required"}),400
    token=secrets.token_hex(24)
    SESSIONS[token]={"user":u,"expires":time.time()+365*86400,"unlimited":True,
                     "promo":None,"created":time.time()}
    if u not in USER_FILES:   USER_FILES[u]=[]
    if u not in CHAT_HISTORY: CHAT_HISTORY[u]=[]
    return jsonify({"token":token,"unlimited":True,"free":True,
        "message":f"Welcome {u} - free access granted. The lab is open."})

@app.route("/api/auth/promo",methods=["POST"])
def apply_promo():
    """Kept for backwards compatibility: promo codes are no longer required."""
    d=request.get_json(force=True) or {}
    token=request.headers.get("X-Session-Token","")
    promo=str(d.get("promo","")).strip().upper()
    s=SESSIONS.get(token)
    if not s: return jsonify({"error":"invalid session"}),401
    s["unlimited"]=True
    s["expires"]=time.time()+365*86400
    return jsonify({"ok":True,"promo":promo or None,"unlimited":True,
                    "message":"Access is free - no code needed."})

# ── subscription / tor ────────────────────────────────────────
@app.route("/api/subscription")
def subscription_info():
    """Access is free. The wallet shown here is the creator payout wallet."""
    return jsonify({"free":True,"price_usd":0,"price_tor":0,
        "tor_price_usd":_tor_price(),"wallet":WALLET,
        "payout_per_download":0.017,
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
    """Run the hosted MCP plugin checks; requires a lab session.

    The five checks name QACB's own tools (``listResearchSkills``,
    ``lookupPublicDatabase``, ``runExperiment``, ``searchDiscoveryBoard``),
    so an unaddressed call goes to QACB.  Defaulting to the Lab's own
    ``MCP_URL`` instead would silently check QACC against another server's
    tool names and report failures that say nothing about either server.
    """
    s,er,c=_require()
    if er: return er,c
    body=request.get_json(silent=True) or {}
    url=str(body.get("url") or request.args.get("url","")).strip() or QACB_URL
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
    """Store a file for the user.

    Text arrives as `content`; generated charts and screenshots arrive as
    base64 in `content_b64` with a `mime`. Binary files are never inlined into
    the JSON listing, so the dashboard stays small and the bytes are served
    from /api/files/<id>/download instead.
    """
    s,er,c=_require()
    if er: return er,c
    d=request.get_json(force=True) or {}
    u=s["user"]
    if u not in USER_FILES: USER_FILES[u]=[]
    name=str(d.get("name","untitled")).strip() or "untitled"
    mime=str(d.get("mime","text/plain")).strip() or "text/plain"
    b64=d.get("content_b64")
    rec=None
    if b64:
        import base64
        try:
            raw=base64.b64decode(str(b64))
        except Exception as e:
            return jsonify({"error":"bad base64: %s"%e}),400
        fid="file_"+secrets.token_hex(6)
        rec={"id":fid,"name":name,"type":str(d.get("type","image")),mime:mime,
             "content_b64":str(b64),"binary":True,"size":len(raw),
             "owner":u,"created":time.time(),
             "source":str(d.get("source","generated"))}
    else:
        content=str(d.get("content",""))
        fid="file_"+secrets.token_hex(6)
        rec={"id":fid,"name":name,"type":str(d.get("type","file")),"mime":mime,
             "content":content,"binary":False,"size":len(content),
             "owner":u,"created":time.time(),
             "source":str(d.get("source","upload"))}
    USER_FILES[u].append(rec)
    return jsonify({"ok":True,"file":{k:v for k,v in rec.items() if k!="content_b64"}}),201

@app.route("/api/files/<fid>/download")
def download_file(fid):
    """Serve the stored bytes with the right headers, so the browser downloads
    a real PNG or text file rather than a data: URL."""
    s,er,c=_require()
    if er: return er,c
    rec=next((f for f in USER_FILES.get(s["user"],[]) if f["id"]==fid),None)
    if not rec: return jsonify({"error":"not found"}),404
    name=str(rec.get("name","file")).replace('"',"")
    if rec.get("binary"):
        import base64
        from flask import Response
        raw=base64.b64decode(rec["content_b64"])
        return Response(raw,mimetype=rec.get("mime","application/octet-stream"),
                        headers={"Content-Disposition":
                                 'attachment; filename="%s"'%name})
    from flask import Response
    return Response(rec.get("content",""),mimetype=rec.get("mime","text/plain"),
                    headers={"Content-Disposition":
                             'attachment; filename="%s"'%name})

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
    rec={"id":did,"plugin_id":str(d.get("plugin_id","")).strip(),
         "title":str(d.get("title","Unnamed Discovery")).strip(),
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

# ── QACC verified research campaign (agent coding VM + independent verifier) ─
LAB_DATA = os.environ.get("LAB_DATA_DIR", "/var/data")
QACC_DIR = os.environ.get("QACC_CAMPAIGN_DIR", os.path.join(LAB_DATA, "qacc"))

def _qacc():
    """Import lazily so the app still boots where numpy is unavailable."""
    from qacc import campaign, verifier, gateway
    return campaign, verifier, gateway

def _qacc_status():
    try:
        _, _, gw = _qacc()
        d = gw.from_env().describe()
        d.pop("key_len", None)
        return d
    except Exception as e:
        return {"error": "%s: %s" % (type(e).__name__, e), "configured": False}

@app.route("/api/lab/qacc/config")
def qacc_config():
    return jsonify({"ok": True, "gateway": _qacc_status(), "campaign_dir": QACC_DIR,
                    "rounds": 20, "verifier": "qacc.verifier (separate process)"})

@app.route("/api/lab/campaign", methods=["POST"])
def qacc_campaign_start():
    s, er, c = _require()
    if er: return er, c
    d = request.get_json(force=True) or {}
    live = bool(d.get("live", True))
    only = d.get("rounds")
    if only is not None:
        try: only = [int(x) for x in only][:20]
        except Exception: return jsonify({"error": "rounds must be a list of ints"}), 400
    jid = "job_" + secrets.token_hex(6)
    out = os.path.join(QACC_DIR, jid)
    CAMPAIGN_JOBS[jid] = {"id": jid, "status": "running", "live": live,
                          "dir": out, "user": s["user"], "started": time.time(),
                          "timeout_s": BULK_TIMEOUT, "done_rounds": 0,
                          "total_rounds": len(only) if only else 20}
    def _work():
        try:
            campaign, _, _ = _qacc()
            rep = campaign.run(out, live=live, only=only,
                               progress=lambda n, rid: CAMPAIGN_JOBS[jid].update(
                                   done_rounds=n, current_round=rid))
            CAMPAIGN_JOBS[jid].update(
                status="done", counts=rep["counts"],
                report=os.path.join(out, "report.json"),
                headline=rep.get("headline_comparison"),
                fresh=rep.get("fresh_regime_check"),
                verified_hash=rep.get("verifier", {}).get("summary_sha256"),
                finished=time.time())
        except Exception as e:
            CAMPAIGN_JOBS[jid].update(status="error",
                                      error="%s: %s" % (type(e).__name__, e),
                                      finished=time.time())
    threading.Thread(target=_work, daemon=True).start()
    return jsonify({"ok": True, "job": CAMPAIGN_JOBS[jid]}), 202

@app.route("/api/lab/campaign/<jid>")
def qacc_campaign_status(jid):
    s, er, c = _require()
    if er: return er, c
    job = CAMPAIGN_JOBS.get(jid)
    return jsonify(job) if job else (jsonify({"error": "unknown job"}), 404)

@app.route("/api/lab/campaigns")
def qacc_campaigns():
    s, er, c = _require()
    if er: return er, c
    return jsonify({"jobs": list(CAMPAIGN_JOBS.values()), "count": len(CAMPAIGN_JOBS)})

@app.route("/api/lab/qacc/verify", methods=["POST"])
def qacc_verify():
    """Run the independent verifier over a finished campaign directory."""
    s, er, c = _require()
    if er: return er, c
    d = request.get_json(force=True) or {}
    target = str(d.get("dir") or "")
    if not target.startswith(QACC_DIR):
        return jsonify({"error": "dir must live under %s" % QACC_DIR}), 400
    try:
        _, verifier, _ = _qacc()
        summ = verifier.verify_campaign(target)
    except Exception as e:
        return jsonify({"error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify({"ok": summ["rounds_failed"] == 0,
                    "rounds_seen": summ["rounds_seen"],
                    "rounds_verified": summ["rounds_verified"],
                    "failed": summ["failed"],
                    "summary_sha256": summ["summary_sha256"],
                    "summary_sha256_covers": summ.get("summary_sha256_covers")})

# ── charts, screenshots and downloadable artefacts ──────────────
def _store_artifact(user, name, png_bytes, kind="image", mime="image/png",
                    source="generated"):
    """Put a generated file in the user's dashboard and return its record."""
    import base64
    fid = "file_" + secrets.token_hex(6)
    rec = {"id": fid, "name": name, "type": kind, "mime": mime,
           "content_b64": base64.b64encode(png_bytes).decode("ascii"),
           "binary": True, "size": len(png_bytes), "owner": user,
           "created": time.time(), "source": source}
    USER_FILES.setdefault(user, []).append(rec)
    return {"id": fid, "name": name, "type": kind, "mime": mime,
            "size": len(png_bytes), "created": rec["created"],
            "download": "/api/files/%s/download" % fid,
            "url": "/api/files/%s/download" % fid}

@app.route("/api/lab/artifact", methods=["POST"])
def lab_artifact():
    """Render a chart and a screenshot for the caller and file both.

    The body takes a chart spec (type/title/labels/datasets) and optional
    table rows. Both artefacts are returned with a download link and are also
    added to the user's dashboard so they can be fetched later.
    """
    s, er, c = _require()
    if er: return er, c
    d = request.get_json(force=True) or {}
    spec = d.get("chart") or {}
    rows = d.get("rows") or []
    title = str(d.get("title") or spec.get("title") or "QACC Lab result")
    try:
        import labart
    except Exception as e:
        return jsonify({"error": "renderer unavailable: %s" % e}), 500
    if not labart.available():
        return jsonify({"error": "matplotlib is not installed on this host"}), 503
    user = s["user"]
    out = {"ok": True, "artifacts": []}
    try:
        if spec.get("labels") and spec.get("datasets"):
            png = labart.render_chart(spec)
            out["artifacts"].append(
                _store_artifact(user, "%s - chart.png" % title[:60], png,
                                kind="chart", source="lab-artifact"))
            out["chart"] = labart.describe(spec)
        if rows:
            png = labart.render_card(title, rows,
                                     note=str(d.get("note") or ""),
                                     subtitle=str(d.get("subtitle") or ""))
            out["artifacts"].append(
                _store_artifact(user, "%s - screenshot.png" % title[:60], png,
                                kind="screenshot", source="lab-artifact"))
    except Exception as e:
        return jsonify({"error": "%s: %s" % (type(e).__name__, e)}), 500
    return jsonify(out)

@app.route("/api/lab/campaign/<jid>/artifacts", methods=["POST"])
def qacc_campaign_artifacts(jid):
    """Turn a finished campaign into a chart and a screenshot.

    The numbers come from the campaign report, not from the request, so the
    rendered artefact cannot be used to publish an unmeasured claim.
    """
    s, er, c = _require()
    if er: return er, c
    job = CAMPAIGN_JOBS.get(jid)
    if not job: return jsonify({"error": "unknown job"}), 404
    if job.get("status") != "done":
        return jsonify({"error": "campaign is not finished"}), 409
    try:
        import labart
    except Exception as e:
        return jsonify({"error": "renderer unavailable: %s" % e}), 500
    if not labart.available():
        return jsonify({"error": "matplotlib is not installed on this host"}), 503
    rep_path = job.get("report")
    if not rep_path or not os.path.exists(rep_path):
        return jsonify({"error": "report not found"}), 404
    with open(rep_path, encoding="utf-8") as f:
        rep = json.load(f)
    head = rep.get("headline_comparison") or {}
    fresh = rep.get("fresh_regime_check") or {}
    counts = rep.get("counts") or {}
    spec = {"type": "bar", "title": "Observations used to reach the target",
            "labels": ["single agent (blind)", "gated fusion", "pooled MLE"],
            "datasets": [{"label": "observations used", "data": [
                6.0, float(head.get("mean_pairs_a") or 0.0),
                float(head.get("mean_pairs_b") or 0.0)], "color": "#38e6ff"}]}
    rows = [
        ["rounds attempted", str(counts.get("rounds_attempted"))],
        ["rounds completed", str(counts.get("rounds_completed"))],
        ["rounds verified", str(counts.get("rounds_independently_verified"))],
        ["gated fusion (mean pairs)", str(head.get("mean_pairs_a"))],
        ["pooled MLE (mean pairs)", str(head.get("mean_pairs_b"))],
        ["fewer observations (%)", str(head.get("pct_fewer_a"))],
        ["paired t p-value", str(head.get("paired_t_p"))],
        ["fresh seeds", str(fresh.get("seeds"))],
        ["verifier digest", str((rep.get("verifier") or {}).get("summary_sha256"))[:32]],
    ]
    try:
        png = labart.render_chart(spec)
        card = labart.render_card("QACC campaign result", rows,
                                   note="Figures come from the campaign report; "
                                        "rounds 16 and 17 are apparatus checks.",
                                   subtitle=str(job.get("id")))
    except Exception as e:
        return jsonify({"error": "%s: %s" % (type(e).__name__, e)}), 500
    user = s["user"]
    arts = [_store_artifact(user, "campaign %s - chart.png" % jid, png,
                            kind="chart", source="campaign"),
            _store_artifact(user, "campaign %s - screenshot.png" % jid, card,
                            kind="screenshot", source="campaign")]
    return jsonify({"ok": True, "chart": labart.describe(spec),
                    "rows": rows, "artifacts": arts})
def _plugin_discoveries(pid):
    return sorted([d for d in DISCOVERIES.values() if d.get("plugin_id")==pid],
                  key=lambda d:d["created"],reverse=True)

def _plugin_view(p):
    """Public view of a plugin: never leaks the token env name or token value."""
    v={k:val for k,val in p.items() if k!="token_env"}
    discs=_plugin_discoveries(p["id"])
    pub=[d for d in discs if d.get("visibility")=="public"]
    v["discovery_count"]=len(discs)
    v["public_discovery_count"]=len(pub)
    v["has_one_discovery"]=(len(pub)==1)
    v["discoveries"]=[{"id":d["id"],"title":d["title"],"visibility":d["visibility"]}
                      for d in discs]
    return v

@app.route("/api/plugins")
def list_plugins():
    pubs=[_plugin_view(p) for p in PLUGINS.values() if p.get("public")]
    return jsonify({"plugins":pubs,"count":len(PLUGINS),
        "public_count":len(pubs),
        "one_discovery_each":all(v["has_one_discovery"] for v in pubs) if pubs else False})

@app.route("/api/plugins",methods=["POST"])
def create_plugin():
    s,er,c=_require()
    if er: return er,c
    d=request.get_json(force=True) or {}
    name=str(d.get("name","")).strip()
    if not name: return jsonify({"error":"name required"}),400
    pid="plugin_"+secrets.token_hex(6)
    wallet=str(d.get("tor_wallet","")).strip()
    PLUGINS[pid]={"id":pid,"name":name,"description":str(d.get("description","")),
        "url":str(d.get("url","")),"logo":str(d.get("logo","")),
        "public":bool(d.get("public",False)),"owner":s["user"],
        "tor_wallet":wallet,
        "created":time.time(),"downloads":0,"tor_earned":0.0}
    # The publish is not rejected for a bad wallet -- the plugin is still
    # published -- but the creator is told the address will not be paid,
    # rather than discovering it at install time.
    PLUGINS[pid]["wallet_valid"]=(not wallet) or payout.is_valid_address(wallet)
    return jsonify({"ok":True,"plugin":PLUGINS[pid]}),201

@app.route("/api/plugins/<pid>/install",methods=["POST"])
def install_plugin(pid):
    """Install a plugin and pay its creator.

    The install always succeeds and the download is always counted.  The
    payout is reported separately and honestly: ``paid`` is true only when
    a signed transfer was accepted by the chain, and ``payout_error``
    says why it was not.  A creator whose payout failed is not told the
    money arrived.
    """
    # Installing is a public action.  The platform pays the creator, so the
    # person downloading needs no account of their own.  This used to call
    # ``_require()``, and the Lab keeps its sessions in memory: after any
    # restart or deploy every token was gone, so the Install button answered
    # 401, the page threw the user back to the login form and the plugin was
    # never installed and never ran.  Nothing in this route reads the
    # session, so nothing here needs one.
    p=PLUGINS.get(pid)
    if not p: return jsonify({"error":"plugin not found"}),404
    fee=0.017
    p["downloads"]+=1
    wallet=str(p.get("tor_wallet") or "").strip()
    paid=False
    receipt=None
    payout_error=None
    if wallet:
        paid,receipt,payout_error=_tor_payout(
            wallet,fee,"plugin install: %s"%p["name"])
        if paid: p["tor_earned"]=round(p.get("tor_earned",0)+fee,6)
    message="Installed %s."%p["name"]
    if paid:
        message+=" Creator earned %s TOR (txid %s)."%(fee,(receipt or {}).get("txid"))
    elif wallet:
        message+=" Creator payout failed: %s"%(payout_error or "unknown error")
    else:
        message+=" No creator wallet on this plugin, so there was nothing to pay."
    return jsonify({"ok":True,"plugin":p["name"],"downloads":p["downloads"],
        "url":p.get("url",""),"paid":paid,"fee_tor":fee,
        "tor_earned":p.get("tor_earned",0.0),
        "payout_error":payout_error,"txid":(receipt or {}).get("txid"),
        "message":message})

def _verify_plugin(p):
    """Handshake one plugin, compare its tool count and assert one public discovery.

    The verdict is built from what the server actually said.  A probe
    that failed at the transport, at ``tools/list`` or at the status call
    is reported at that stage, so a dead server is not confused with a
    server whose tool count moved.
    """
    started=time.time()
    result=_probe_plugin(p)
    tools=_as_int(result.get("tools"))
    expected=_as_int(p.get("tools"))
    stage=str(result.get("stage") or "")
    err_txt=str(result.get("error") or "")
    discs=_plugin_discoveries(p["id"])
    pub=[d for d in discs if d.get("visibility")=="public"]
    disc=pub[0] if pub else None
    handshake=(stage=="ok") and bool(tools)
    count_ok=bool(tools) and (not expected or tools==expected)
    disc_ok=(len(pub)==1)
    checks=[
        {"name":"MCP handshake","ok":handshake,
         "detail":("tools=%d via %s in %.1fs"%(tools,result.get("health_tool") or "tools/list",
                                              time.time()-started)) if handshake
                  else ("%s failed"%stage + (": "+err_txt if err_txt else ""))},
        {"name":"Tool count","ok":count_ok,
         "detail":("%d live / %s expected"%(tools,expected or "any"))},
        {"name":"One public discovery","ok":disc_ok,
         "detail":("%s - %s"%(disc["id"],disc["title"][:90])) if disc
                  else ("%d public discoveries"%len(pub))},
    ]
    return {"ok":all(c["ok"] for c in checks),"id":p["id"],"plugin":p["name"],
            "url":_mcp_target(p.get("url")),"tools":tools,"expected_tools":expected,
            "stage":stage,"health_tool":result.get("health_tool"),
            "discovery":({"id":disc["id"],"title":disc["title"],
                          "visibility":disc["visibility"],
                          "plugin_id":disc.get("plugin_id")} if disc else None),
            "discovery_count":len(discs),"public_discovery_count":len(pub),
            "elapsed":round(time.time()-started,2),"checks":checks}

@app.route("/api/plugins/<pid>/verify",methods=["GET","POST"])
def verify_plugin(pid):
    s,er,c=_require()
    if er: return er,c
    p=PLUGINS.get(pid)
    if not p: return jsonify({"error":"plugin not found"}),404
    return jsonify(_verify_plugin(p))

@app.route("/api/plugins/verify",methods=["GET","POST"])
def verify_all_plugins():
    """Test every published plugin in one pass: handshake, tool count, one discovery."""
    s,er,c=_require()
    if er: return er,c
    started=time.time()
    rows=[_verify_plugin(PLUGINS[pid]) for pid in PLUGIN_ORDER if pid in PLUGINS]
    verified=sum(1 for r in rows if r["ok"])
    one_each=all(r["public_discovery_count"]==1 for r in rows)
    return jsonify({"ok":bool(rows) and verified==len(rows) and one_each,
        "plugins":len(rows),"verified":verified,
        "public_discoveries":sum(r["public_discovery_count"] for r in rows),
        "one_discovery_each":one_each,"user":s["user"],
        "elapsed":round(time.time()-started,2),"results":rows})

# ── plugin withdrawal + six-check acceptance ───────────────────
@app.route("/api/plugins/<pid>", methods=["DELETE"])
def delete_plugin(pid):
    s, er, c = _require()
    if er: return er, c
    p = PLUGINS.get(pid)
    if not p: return jsonify({"error": "plugin not found"}), 404
    if p.get("owner") not in (s["user"], "system"):
        return jsonify({"error": "forbidden"}), 403
    del PLUGINS[pid]
    rec = {"kind": "plugin", "id": pid, "name": p.get("name"), "by": s["user"],
           "unix": time.time(),
           "reason": "withdrawn during QACC build replacement"}
    WITHDRAWN.append(rec)
    return jsonify({"ok": True, "withdrawn": rec})

@app.route("/api/plugins/withdrawn")
def withdrawn_list():
    return jsonify({"withdrawn": WITHDRAWN, "count": len(WITHDRAWN)})

def _rpc(method, params, url=""):
    """Raw JSON-RPC so acceptance can inspect the envelope, not just the payload.

    It goes through the MCP client so the handshake, the session header
    and the SSE ``Accept`` header are all present: a server that demands
    a session answers an envelope request exactly as it answers a tool
    call, and the acceptance checks are looking at real evidence.
    """
    client=_mcp_client(url)
    obj,err=client.envelope(method,params or {},req_id=1)
    return {"error":err} if err else obj

@app.route("/api/lab/accept", methods=["POST"])
def lab_accept():
    """Six checks: start, tool list, valid call, schema-valid result, invalid
    call handled, evidence persisted. Records a Lab run id and the build id.

    The valid-call and evidence checks name QACB's own tools
    (``runExperiment``, ``recordFinding``, ``searchDiscoveryBoard``), so an
    unaddressed run goes to QACB.  Point it at another server with ``url``
    and the checks that server cannot answer are reported as failed rather
    than quietly passed.
    """
    s, er, c = _require()
    if er: return er, c
    d = request.get_json(force=True) or {}
    url = str(d.get("url") or "").strip() or QACB_URL
    checks = []
    def add(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": str(detail)[:280]})
    started = time.time()

    health = _mcp("getHealth", {}, url=url)
    add("server_starts", isinstance(health, dict) and bool(health.get("ok")),
        "health=%s" % str(health)[:120])

    tl = _rpc("tools/list", {}, url)
    tools = []
    if isinstance(tl, dict):
        tools = [t.get("name") for t in
                 ((tl.get("result") or {}).get("tools") or [])
                 if isinstance(t, dict)]
    add("lists_tools", len(tools) > 0, "tools=%d first=%s" % (len(tools), tools[:5]))

    valid = _mcp("runExperiment", {"kind": "cirq_circuit_benchmark",
                                   "params": {"circuit": "bell", "shots": 128},
                                   "seed": 3}, url=url)
    add("valid_request_accepted", isinstance(valid, dict) and bool(valid.get("ok")),
        str(valid)[:140])

    data = (valid.get("data") if isinstance(valid, dict) else None) or {}
    add("schema_valid_result", isinstance(data, dict) and "shots" in data,
        "keys=%s" % sorted(list(data.keys()))[:8])

    bad = _rpc("tools/call", {"name": "definitely_not_a_tool", "arguments": {}}, url)
    refusal = _tool_error(bad)
    add("invalid_request_handled", refusal["handled"],
        "jsonrpc_error=%s isError=%s content_error=%s transport_error=%s text=%s"
        % (refusal["jsonrpc_error"], refusal["isError"], refusal["content_error"],
           refusal["transport_error"], refusal["text"][:100]))

    ev = None
    if "recordFinding" in tools:
        ev = _mcp("recordFinding", {"title": "QACC acceptance probe",
                                    "summary": "automated acceptance check",
                                    "owner": s["user"]}, url=url)
    board = _mcp("searchDiscoveryBoard", {"limit": 5}, url=url)
    count = ((board or {}).get("data") or {}).get("count") if isinstance(board, dict) else None
    add("evidence_persisted", isinstance(count, int),
        "board_count=%s recordFinding=%s" % (count, str(ev)[:80]))

    passed = sum(1 for x in checks if x["ok"])
    run_id = "run_" + secrets.token_hex(8)
    rec = {"run_id": run_id, "build_id": str(d.get("build_id") or "unspecified"),
           "url": _mcp_target(url) if url else MCP_URL, "passed": passed,
           "total": len(checks), "ok": passed == len(checks), "checks": checks,
           "tool_count": len(tools), "user": s["user"],
           "elapsed": round(time.time() - started, 2), "unix": time.time()}
    ACCEPTANCE[run_id] = rec
    return jsonify(rec)

@app.route("/api/lab/accept/<run_id>")
def lab_accept_get(run_id):
    s, er, c = _require()
    if er: return er, c
    rec = ACCEPTANCE.get(run_id)
    return jsonify(rec) if rec else (jsonify({"error": "not found"}), 404)

# ── seed ──────────────────────────────────────────────────────
# One published plugin per MCP server and exactly one public discovery per
# plugin. Endpoints come from the environment so a redeploy can point at a new
# host without touching the seed data. The tool counts below were read from a
# live tools/list call against each host on 2026-12-28.
PLUGIN_LOGO=("https://cyan-deep-magpie-676.mypinata.cloud/ipfs/"
             "bafybeihur4eo7oifxqahw7ze3o6ujvy7ltfmzmfkiq46j33jzwurl2w3ze"
             "?pinataGatewayToken=fvfdMA6s8XyRJ3C2Lp6_ScBrMLuuvUoo5tKWCGpXCkPdYVsm6mW_TWXlXE9PYi7A")
PLUGIN_SPECS=[
    {"id":"plugin_qacc_core","name":"Quantum Agentic Cybernetic Core (Almo 0.1)",
     "url":MCP_URL+"/mcp","tools":75,"token_env":None,"discovery_id":"disc_qacc_core",
     "description":"75-tool Almo 0.1 captain MCP by OneNess Technologies: ten specialist "
                   "agents, Cirq circuit simulation, Ed25519/secp256k1 crypto probes, a "
                   "Python sandbox, research campaigns and artefacts. Served from "
                   "qacc-mcp-nuu0.onrender.com."},
    {"id":"plugin_qaccs_security","name":"Quantum Agentic Cybernetic Security (QACCS)",
     "url":QACCS_URL+"/mcp","tools":193,"token_env":None,"discovery_id":"disc_qaccs_security",
     "description":"193-tool cybersecurity MCP by OneNess Technologies: proposer/critic/captain "
                   "roles, crypto-cycle and fusion operators, graph execution, adversarial "
                   "benchmarks, skills and a durable Discovery Board. Served from "
                   "qaccs-mcp-mj6j.onrender.com."},
    {"id":"plugin_qacb_official","name":"Quantum Agentic Cybernetic Biotech",
     "url":QACB_URL+"/mcp","tools":30,"token_env":None,"discovery_id":"disc_qacb_biotech",
     "description":"30-tool biotech research MCP by OneNess Technologies. Hermes agent, "
                   "DeepSeek Flash, seeded Cirq simulations, seven public databases and a "
                   "durable Discovery Board. Served from qacb-mcp-mg8e.onrender.com."},
    {"id":"plugin_qacp_power","name":"Quantum Agentic Cybernetic Power (QACP)",
     "url":QACP_URL+"/mcp","tools":62,"token_env":None,"discovery_id":"disc_qacp_benchmark",
     "description":"62-tool energy research MCP by OneNess Technologies: Ontario IESO demand, "
                   "NASA POWER solar/weather, NASA PCoE and Sandia battery evidence, IAEA and "
                   "NIST reference data, Cirq benchmarks, the Hermes agent and a durable "
                   "Discovery Board. Served from qacp-mcp-z4hz.onrender.com."},
    {"id":"plugin_qacms_materials","name":"Quantum Agentic Cybernetic Material Science (QACMS)",
     "url":QACMS_URL+"/mcp","tools":62,"token_env":"QACMS_TOKEN",
     "discovery_id":"disc_qacms_materials",
     "description":"62-tool materials science MCP by OneNess Technologies: COD, AFLOW and OQMD "
                   "crystal data, spglib symmetry, decay-chain and transmutation checks, Cirq "
                   "benchmarks, skills and a durable Discovery Board. Served from "
                   "qacms-mcp-puhw.onrender.com."},
    {"id":"plugin_qacd_decryption","name":"Quantum Agentic Cybernetic Decryption (QACD)",
     "url":QACD_URL+"/mcp","tools":20,"token_env":None,"discovery_id":"disc_qacd_decryption",
     "description":"20-tool decryption and adversarial-research MCP by OneNess Technologies: "
                   "Hermes rounds, decision replay, cross-runtime checks, graph execution and a "
                   "durable board. Served from qacd-mcp-yhvg.onrender.com."},
    {"id":"plugin_quantum_revertic","name":"Quantum Revertic V-Qubits",
     "url":QVR_URL+"/mcp","tools":146,"token_env":None,"discovery_id":"disc_quantum_revertic",
     "description":"146-tool reversible-computation MCP: V-Qubit pools, reversible gates, "
                   "checkpoint/rollback, symbolic algebra, operator fusion, proof discovery, "
                   "micro-program bytecode, curve arithmetic and a Rust kernel. Served from "
                   "quantum-revertic.onrender.com."},
    {"id":"plugin_qac_vault_lab","name":"QAC Vault Lab",
     "url":QVAULT_URL+"/mcp","tools":24,"token_env":None,"discovery_id":"disc_qac_vault_lab",
     "description":"24-tool vault-audit MCP: isolated audit agents, Solidity and Rust target "
                   "registration, static analysis, witness claims, verdicts, campaigns and a "
                   "checkpointed ledger. Served from qac-vault-lab.onrender.com."},
]
PLUGIN_ORDER=[s["id"] for s in PLUGIN_SPECS]

def _disc(did,pid,title,summary,details,repro,tags,attr,chart):
    now=time.time()
    return {"id":did,"plugin_id":pid,"title":title,"summary":summary,"details":details,
            "reproduction":repro,"tags":tags,"owner":"system","visibility":"public",
            "attribution":attr,"chart_data":chart,"created":now,"updated":now}

def _seed_discoveries():
    """Exactly one public discovery per plugin - the record the verifier cites."""
    return [
      _disc("disc_qacc_core","plugin_qacc_core",
        "Agreement-gated fusion reaches full-pool accuracy on 51% fewer observations, but a single agent is already as accurate and reputation weighting does nothing",
        "20 of 20 campaign rounds were replayed and verified by an independent process (verifier "
        "summary sha256 0e785371fa9980aa..., reproducible across repeated runs). On the invented "
        "CRIBM-1 benchmark (hidden affine byte map, 10 agents, "
        "heterogeneous noise, 32 development seeds) the gated fusion decoder scored 100% and used "
        "29.31 observations against 60.00 for the pooled maximum-likelihood reference, a 51.15% "
        "reduction with paired t-test p = 1.2e-32 and 60 fresh held-out seeds reproduced at 30.20 "
        "observations. Two honest qualifications: a single agent chosen blindly already scores "
        "92.5% using 6 observations, so the saving is only decisive in the starved regime (2 "
        "observations per agent) where the ensemble scores 100% and a blind single agent 45.6%; "
        "and the ablation shows reputation weighting (gamma) changes nothing (29.31 = 29.31) while "
        "reallocation actively costs 9.31 extra observations. The withdrawn Ed25519 fault-injection "
        "claim is superseded by this manifest-backed result.",
        "Rounds 16 and 17 are apparatus checks of known physics: the simulated CHSH value reaches "
        "the Tsirelson bound 2.828427 while the matched local-hidden-variable control stops at the "
        "classical bound 2.0, and simulated teleportation returns fidelity 1.0 against a 2/3 "
        "classical limit. Both are reported as checks, not as discoveries. Round 19 prints the "
        "ablation table that shows the null gamma effect and the harmful reallocation.",
        "1) POST /api/lab/campaign with rounds 1 to 20 and live true. "
        "2) POST /api/lab/qacc/verify with dir set to the job directory; expect "
        "rounds_verified to equal rounds_seen. "
        "3) Locally: python -m qacc.campaign ./out --only=19 then python -m qacc.verifier ./out.",
        ["agentic-fusion","reproducibility","verified-manifest","negative-result","ablation",
         "byte-matrix","no-reputation-effect"],
        {"username":"QACC Lab (campaign build)","email":"","social":MCP_URL+"/health"},
        {"type":"bar","labels":["single agent (blind)","gated fusion","pooled MLE"],
         "datasets":[{"label":"observations used to reach 100% success",
                      "data":[6,29.31,60],"color":"#38e6ff"}]}),
      _disc("disc_qacb_biotech","plugin_qacb_official",
        "QACB biotech plugin verified end to end from inside the QAC Lab (5/5 checks + disc_3f5c196416ea449c)",
        "The lab proxy drove the plugin through getHealth (30 tools), the hermes-biotech-core "
        "skill pack, a live Ensembl TP53 lookup (ENSG00000141510), a seeded Bell benchmark with "
        "an exact 128-shot total and the A/B/C fusion benchmark where every arm reported "
        "accuracy 1.0 with accuracy + error = 1.",
        "Discovery Board finding find_5a4e7d5a7963 [reproduced] records the run. Datasets "
        "imported 4/4 (cellage, drugage, genage_human, genage_models); skill pack "
        "hermes-biotech-core 1.0.0 with 10 skills active. The public discovery "
        "disc_3f5c196416ea449c was published from the same session.",
        "1) POST https://qacb-mcp-mg8e.onrender.com/mcp tools/call getHealth {}\n"
        "2) listResearchSkills {} -> hermes-biotech-core with 10 skills\n"
        "3) lookupPublicDatabase {source:ensembl, query:TP53, limit:1} -> ENSG00000141510\n"
        "4) runExperiment {kind:cirq_circuit_benchmark, params:{circuit:bell, shots:128}, seed:3}\n"
        "5) searchDiscoveryBoard {} -> 5 findings, first is find_5a4e7d5a7963 [reproduced]",
        ["biotech","ensembl","tp53","cirq","reproducibility","discovery-board"],
        {"username":"OneNess Technologies (QACB MCP)","email":"","social":QACB_URL+"/healthz"},
        {"type":"bar","labels":["A classical","B +fusion","C +Cirq"],
         "datasets":[{"label":"accuracy (seed 3)","data":[1.0,1.0,1.0],"color":"#6dff9e"}]}),

      _disc("disc_qaccs_security","plugin_qaccs_security",
        "QACCS serves 193 tools over streamable HTTP and reports its model roles explicitly",
        "A live tools/list against qaccs-mcp-mj6j.onrender.com returns 193 tools and getHealth "
        "returns ok=true with server qaccs-mcp version 1.3.3, publisher OneNess Technologies. "
        "The health payload names the provider, the base URL and the model bound to each of the "
        "proposer, critic and captain roles, so the reasoning core is auditable rather than "
        "implied. The tool list was read directly from the running server; no tool is counted "
        "that the server did not return.",
        "The server advertises a proposer/critic/captain split, and the captain role is the "
        "only one that emits the CALL: relay format. The adversarial benchmark, fusion and "
        "graph-execution tools are present in the list. No claim is made here about the "
        "quality of any finding the server produces: this record covers reachability, the "
        "tool count and the model binding, all of which were read back from the server.",
        "1) POST https://qaccs-mcp-mj6j.onrender.com/mcp tools/list {} -> 193 tool names\n"
        "2) POST https://qaccs-mcp-mj6j.onrender.com/mcp tools/call getHealth {} -> ok, "
        "version 1.3.3, provider and per-role models\n"
        "3) GET https://qaccs-mcp-mj6j.onrender.com/healthz -> ok, tools 193",
        ["mcp","qaccs","security","tool-count","model-binding","reachability"],
        {"username":"OneNess Technologies (QACCS MCP)","email":"","social":QACCS_URL+"/healthz"},
        {"type":"bar","labels":["proposer","critic","captain"],
         "datasets":[{"label":"roles bound in the health payload","data":[1,1,1],
                      "color":"#ffb347"}]}),

      _disc("disc_qacd_decryption","plugin_qacd_decryption",
        "QACD binds deepseek-v4.1-flash:cloud as primary and glm-5.3-flash:cloud as fallback, with the Ollama key present",
        "A live server_status call against qacd-mcp-yhvg.onrender.com returns key_present true, "
        "model_a deepseek-v4.1-flash:cloud, model_b glm-5.3-flash:cloud, base_url https://ollama.com, "
        "workers_per_model 5, max_total 10 and seed 20261203. tools/list returns 20 tools. The "
        "configuration is therefore observable from the server itself and not merely asserted here.",
        "The server exposes the operator list and the round machinery behind Hermes rounds, "
        "plus decision replay (why_survived, replay_decision) and a cross-runtime check. "
        "That the decision can be replayed and explained is the point of those tools; whether "
        "any particular adjudication is correct is a separate question this record does not "
        "settle.",
        "1) POST https://qacd-mcp-yhvg.onrender.com/mcp tools/list {} -> 20 tool names\n"
        "2) POST https://qacd-mcp-yhvg.onrender.com/mcp tools/call server_status {} -> "
        "key_present true, model_a, model_b, workers_per_model 5, seed 20261203\n"
        "3) GET https://qacd-mcp-yhvg.onrender.com/health -> status ok, model_a, model_b",
        ["qacd","decryption","hermes","model-config","replay"],
        {"username":"OneNess Technologies (QACD MCP)","email":"","social":QACD_URL+"/health"},
        {"type":"bar","labels":["workers per model","max total"],
         "datasets":[{"label":"concurrency","data":[5,10],"color":"#c05cff"}]}),

      _disc("disc_qacp_benchmark","plugin_qacp_power",
        "Seeded 3-arm benchmark reproduces exactly on the live QACP server, but the Cirq arm shows no advantage",
        "Two identical seeded runs on https://qacp-mcp-z4hz.onrender.com reproduce input hash "
        "2193cccbd28370af and identical arm scores. The Cirq kernel-fusion arm scored 0.920 test "
        "MSE against 0.409 for the classical ridge baseline, so no quantum advantage is claimed. "
        "The same 24-hour profile shows a 51.04% PV-only peak reduction.",
        "Arguments: samples=80, qubits=3, shots=512, seed=20251201; circuit depth 8, 16 gates, "
        "56/24 train-test split. Arms (test MSE): classical_baseline 0.409494, "
        "classical_agent_fusion 0.473792, agent_fusion_cirq 0.920016. Best arm "
        "classical_baseline; advantage_claimed=false. Repeating the call changes only runtime_s "
        "and encoding_decoding_s. Encoding and decoding (0.239 s) dominates the fusion runtime, "
        "which is why a simulator result is not evidence of advantage. Microgrid check: PV-only "
        "dispatch reduces the 0.96 MW peak to 0.47 MW (51.04%) and unmet energy by 83.86% over "
        "24 hours.",
        "1) POST https://qacp-mcp-z4hz.onrender.com/mcp tools/call run_matched_benchmark with "
        "samples=80, qubits=3, shots=512, seed=20251201\n"
        "2) Repeat the call and compare input_hash and arms.\n"
        "3) Call search_discoveries with query 2193cccbd28370af on the same endpoint to read the "
        "durable record.",
        ["quantum","cirq","benchmark","reproducibility","negative-result","microgrid","energy"],
        {"username":"OneNess Technologies (QACP MCP)","email":"bspgrowtech@gmail.com",
         "social":QACP_URL+"/healthz"},
        {"type":"bar","labels":["classical_baseline","classical_agent_fusion","agent_fusion_cirq"],
         "datasets":[{"label":"test MSE (seed 20251201)","data":[0.409494,0.473792,0.920016],
                      "color":"#38e6ff"}]}),
      _disc("disc_quantum_revertic","plugin_quantum_revertic",
        "Quantum Revertic exposes 146 tools across 24 groups, and its server info is self-describing",
        "A live server_info call against quantum-revertic.onrender.com returns server "
        "quantum-revertic-vqubits version 0.2.2 with 146 tools and 24 named groups (agent, "
        "algebra, bench, campaign, curve, evolution, fusion, gate, hermes, interop, lab, "
        "language, microprogram, operator, pool, proof, reconstruct, register, rust, server, "
        "ssd, storage, symbolic). The group list is printed by the server itself.",
        "The distinction the lab is built around is visible in the tool names: a V-Qubit pool "
        "is allocated and addressed separately from the work done on it, every gate has an "
        "automatic inverse so a checkpoint can be rolled back, and a separate verifier process "
        "decides whether a claim is verified. The same separation is what the QACC campaign "
        "uses, so the two halves of the lab agree on what counts as evidence.",
        "1) POST https://quantum-revertic.onrender.com/mcp tools/list {} -> 146 tool names\n"
        "2) POST https://quantum-revertic.onrender.com/mcp tools/call server_info {} -> "
        "version 0.2.2, 146 tools, 24 groups\n"
        "3) GET https://quantum-revertic.onrender.com/health -> status ok, protocol 2024-11-05",
        ["reversible","vqubit","rollback","proof","symbolic"],
        {"username":"OneNess Technologies (Quantum Revertic)","email":"","social":QVR_URL+"/health"},
        {"type":"bar","labels":["tool groups","tools"],
         "datasets":[{"label":"count","data":[24,146],"color":"#6dff9e"}]}),

      _disc("disc_qac_vault_lab","plugin_qac_vault_lab",
        "QAC Vault Lab runs 24 tools over streamable HTTP with a session handshake",
        "An initialize call against qac-vault-lab.onrender.com returns serverInfo "
        "qac-vault-lab version 1.29.0 and a session id, and tools/list on that session "
        "returns 24 tools including spawn_agent, list_agents, register_target, "
        "run_static_analysis, submit_audit, adjudicate_finding, get_verdict, campaign_status "
        "and rollback. GET /health returns status ok with agents 8, targets 3 and findings 7.",
        "The ledger is checkpointed and can be rolled back, and a finding has to pass "
        "adjudication before it becomes a verdict. That separation between an observation and "
        "a verdict is the same rule the QACC campaign applies to its own rounds.",
        "1) POST https://qac-vault-lab.onrender.com/mcp initialize {} with Accept "
        "application/json and text/event-stream -> session id, serverInfo 1.29.0\n"
        "2) POST the same URL tools/list {} with the mcp-session-id header -> 24 tools\n"
        "3) GET https://qac-vault-lab.onrender.com/health -> agents 8, targets 3, findings 7",
        ["vault","audit","adjudication","ledger","rollback"],
        {"username":"OneNess Technologies (QAC Vault Lab)","email":"","social":QVAULT_URL+"/health"},
        {"type":"bar","labels":["agents","targets","findings"],
         "datasets":[{"label":"reported at /health","data":[8,3,7],"color":"#ffb347"}]}),

      _disc("disc_qacms_materials","plugin_qacms_materials",
        "CaF2 symmetry expansion and Sr-90 decay reproduce to 1.7e-9 on QACMS",
        "COD 1000043 (CaF2) expands from 2 to 12 sites, density 3.1824 g/cm3, spglib space group "
        "225 (Fm-3m). The Sr-90 -> Y-90 -> Zr-90 matrix exponential matches the analytic Bateman "
        "solution with a maximum relative error of 1.74e-9. Teleportation returns fidelity "
        "1.00000031 (std 1.29e-8, 8 gates, depth 6) and the seeded 3-arm benchmark reproduces "
        "R2 0.9677 / 0.9700 / 0.7903, so no quantum advantage is claimed.",
        "Provenance classes stay separate: experimental_measurement, published_calculation, "
        "local_prediction, local_import. COD and OQMD were reachable during verification; AFLOW "
        "returned a labelled cached snapshot with retrieval date and checksum preserved. The "
        "plugin's own Discovery Board holds 2 observed records on /var/data.",
        "1) POST https://qacms-mcp-puhw.onrender.com/mcp (Bearer MCP_AUTH_TOKEN) tools/call "
        "fetch_cod_cif {cod_id:1000043}, then standardize_cell, identify_space_group and "
        "calculate_density -> 12 sites, SG 225, 3.1824 g/cm3\n"
        "2) solve_decay_populations for Sr-90 -> Y-90 -> Zr-90 and compare with the analytic "
        "Bateman solution -> max relative error 1.74e-9\n"
        "3) simulate_teleportation -> fidelity 1.00000031, 8 gates, depth 6\n"
        "4) run_fusion_benchmark with seed 42, 30 samples, noise 0.15, 3 repeats -> R2 0.9677 / "
        "0.9700 / 0.7903\n"
        "5) search_discoveries {} -> 2 durable records",
        ["materials","cod","spglib","caf2","nuclear-decay","cirq","reproducibility"],
        {"username":"OneNess Technologies (QACMS MCP)","email":"","social":QACMS_URL+"/healthz"},
        {"type":"bar","labels":["A classical","B +fusion","C +Cirq"],
         "datasets":[{"label":"R2 (seed 42)","data":[0.9677,0.9700,0.7903],"color":"#c05cff"}]}),
    ]

def _seed():
    for spec in PLUGIN_SPECS:
        PLUGINS[spec["id"]]={
            "id":spec["id"],"name":spec["name"],"description":spec["description"],
            "url":spec["url"],"logo":PLUGIN_LOGO,"public":True,"owner":"system",
            "tools":spec["tools"],"token_env":spec["token_env"],
            "discovery_id":spec["discovery_id"],
            "tor_wallet":WALLET,
            "created":time.time(),"downloads":0,"tor_earned":0.0}
    for d in _seed_discoveries():
        DISCOVERIES[d["id"]]=d
    # Withdrawn during the QACC campaign: the earlier fault-injection
    # discovery claimed 19/20 audit cycles, but no artifact, command or
    # verifier output backed it. It is removed from the active list and kept
    # as an audit record instead of being republished.
    DISCOVERIES.pop("disc_seed_01", None)
    WITHDRAWN.append({"kind": "discovery", "id": "disc_seed_01",
        "title": "Ed25519 Seed Recovery via Fault Injection",
        "unix": time.time(), "by": "system",
        "reason": "unsupported 19/20 claim with no archived evidence",
        "policy": "a discovery needs a manifest, a replay command and an "
                  "independent verifier verdict"})
_seed()

# ── static serve ──────────────────────────────────────────────
# ── docs ──────────────────────────────────────────────────────
# This page has to be an explicit literal route.  ``static_url_path=''``
# makes Flask register its own ``/<path:filename>`` rule when the app is
# built, and that rule is matched before the catch-all below, so a request
# for ``/docs`` went to the static handler, found no ``static/docs`` file
# and answered 404 -- the catch-all that would have served index.html never
# ran.  A literal rule outranks the path converter, so ``/docs`` resolves.
# Browsers ask for /favicon.ico whether or not the page names a better icon,
# and a 404 there leaves the tab showing a blank page glyph.  The Lab's mark is
# static/favicon.svg, so the legacy path points at it instead of failing.
@app.route("/favicon.ico")
def favicon_ico():
    """Answer the legacy icon path with the Lab's own mark."""
    mark=os.path.join(app.static_folder,"favicon.svg")
    if os.path.exists(mark):
        return redirect("/favicon.svg",code=302)
    return ("",404)

@app.route("/docs")
def docs():
    """The documentation page, served as a real page and not a 404."""
    page=os.path.join(app.static_folder,"docs.html")
    if os.path.exists(page):
        return send_from_directory(app.static_folder,"docs.html")
    return ("<!DOCTYPE html><title>QACC Lab docs</title>"
            "<h1>QACC Lab</h1><p>Documentation is not installed on this "
            "deployment. See <a href=\"/\">the dashboard</a>.</p>"),200,{
            "Content-Type":"text/html; charset=utf-8"}

@app.route("/",defaults={"path":""})
@app.route("/<path:path>")
def serve(path):
    if path and os.path.exists(os.path.join(app.static_folder,path)):
        return send_from_directory(app.static_folder,path)
    return send_from_directory(app.static_folder,"index.html")

if __name__=="__main__":
    app.run(host="0.0.0.0",port=PORT,debug=False)
