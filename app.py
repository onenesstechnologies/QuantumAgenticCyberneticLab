#!/usr/bin/env python3
"""QACC Chatbox backend."""
from __future__ import annotations
import hashlib, json, os, time, secrets, urllib.parse, urllib.request
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS

app = Flask(__name__, static_folder='static', static_url_path='')
CORS(app)
MCP_URL = os.environ.get("MCP_URL","https://qacc-mcp.onrender.com").rstrip("/")
TOR_API = os.environ.get("TOR_API","https://www.torblockchain.fun").rstrip("/")
PORT    = int(os.environ.get("PORT",10000))
SESSIONS = {}; PLUGINS = {}; DOWNLOADS = {}
PROMO_CODES = {"7UP":{"days":7,"unlimited":False},"ANON":{"days":99999,"unlimited":True}}
SUB_USD = 19.99
WALLET  = "TOR1os3f7vcw4n3clhd2twdf6rbffvsjxofuonion"
AGENTS  = ["metis","hypatia","euclid","archimedes","eratosthenes",
           "argus","hephaestus","homer","hermes","sentinel"]

def _get(url):
    try:
        req=urllib.request.Request(url,headers={"Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=10) as r: return json.loads(r.read()),None
    except Exception as e: return None,str(e)

def _post_json(url,payload):
    try:
        data=json.dumps(payload).encode()
        req=urllib.request.Request(url,data=data,method="POST",
            headers={"Content-Type":"application/json","Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=15) as r: return json.loads(r.read()),None
    except Exception as e: return None,str(e)

def _mcp(tool,args=None):
    r,e=_post_json(MCP_URL+"/mcp",{"jsonrpc":"2.0","id":1,"method":"tools/call",
        "params":{"name":tool,"arguments":args or {}}})
    if e: return {"error":e}
    return r.get("result",r)

def _tor_price():
    d,_=_get(TOR_API+"/api/market/tor")
    return d["data"].get("price_usd",3.44) if d and d.get("ok") else 3.44

def _sub_tor(): p=_tor_price(); return round(SUB_USD/p,4)

def _auth(token):
    s=SESSIONS.get(token)
    if not s: return None
    if s.get("unlimited"): return s
    if time.time()>s.get("expires",0): return None
    return s

def _require():
    t=request.headers.get("X-Session-Token") or request.args.get("token","")
    s=_auth(t)
    if not s: return None,jsonify({"error":"unauthorized","hint":"use promo ANON for free access"}),401
    return s,None,None

@app.route("/api/auth/register",methods=["POST"])
def register():
    d=request.get_json(force=True) or {}
    u,pw,promo=str(d.get("username","")).strip(),str(d.get("password","")).strip(),str(d.get("promo","")).strip().upper()
    if not u or not pw: return jsonify({"error":"username and password required"}),400
    token=secrets.token_hex(24)
    plan=PROMO_CODES.get(promo)
    if plan:
        exp=time.time()+plan["days"]*86400; unl=plan.get("unlimited",False)
        msg=f"Promo {promo} — {'unlimited' if unl else str(plan['days'])+' days'} access"
    else:
        exp=time.time()+300; unl=False; msg="5-min trial. Subscribe with TOR coin."
    SESSIONS[token]={"user":u,"expires":exp,"unlimited":unl,"promo":promo or None,"created":time.time()}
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
    if not plan: return jsonify({"error":"invalid promo code"}),400
    s["expires"]=time.time()+plan["days"]*86400; s["unlimited"]=plan.get("unlimited",False); s["promo"]=promo
    return jsonify({"ok":True,"promo":promo,"unlimited":s["unlimited"],"message":f"Promo {promo} applied!"})

@app.route("/api/subscription")
def subscription_info():
    return jsonify({"price_usd":SUB_USD,"price_tor":_sub_tor(),"tor_price_usd":_tor_price(),
        "wallet":WALLET,"wallet_qr":f"https://api.qrserver.com/v1/create-qr-code/?data={WALLET}&size=200x200",
        "onion":"http://tor1os3f7vcw4n3clhd2twdf6rbffvsjxofuonion.onion",
        "links":{"torblockchain":"https://www.torblockchain.fun","torwallet":"https://www.torwallet.fun","torcoin":"https://www.torcoin.fun"},
        "promo":"Use code 7UP for 7 days or ANON for unlimited free access"})

@app.route("/api/tor/price")
def tor_price_route():
    d,e=_get(TOR_API+"/api/market/tor")
    if e: return jsonify({"error":e}),502
    return jsonify(d)

@app.route("/api/chat",methods=["POST"])
def chat():
    s,er,c=_require()
    if er: return er,c
    d=request.get_json(force=True) or {}
    msg=str(d.get("message","")).strip()
    agent=str(d.get("agent","hermes")).lower()
    if agent not in AGENTS: agent="hermes"
    if not msg: return jsonify({"error":"message required"}),400
    result=_mcp("askCaptain",{"message":msg,"entity":f"agent:{agent}"})
    return jsonify({"agent":agent,"message":msg,"response":result,"ts":time.time()})

@app.route("/api/lab/health")
def lab_health():
    s,er,c=_require()
    if er: return er,c
    return jsonify(_mcp("getHealth"))

@app.route("/api/lab/tool",methods=["POST"])
def lab_tool():
    s,er,c=_require()
    if er: return er,c
    d=request.get_json(force=True) or {}
    return jsonify(_mcp(str(d.get("tool","ping")),d.get("args") or {}))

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
    PLUGINS[pid]={"id":pid,"name":name,"description":str(d.get("description","")),"url":str(d.get("url","")),"logo":str(d.get("logo","")),"public":bool(d.get("public",False)),"owner":s["user"],"created":time.time(),"downloads":0,"tor_earned":0.0}
    return jsonify({"ok":True,"plugin":PLUGINS[pid]}),201

@app.route("/api/plugins/<pid>/install",methods=["POST"])
def install_plugin(pid):
    s,er,c=_require()
    if er: return er,c
    p=PLUGINS.get(pid)
    if not p: return jsonify({"error":"plugin not found"}),404
    p["downloads"]+=1; p["tor_earned"]=round(p.get("tor_earned",0)+0.017,6)
    return jsonify({"ok":True,"plugin":p["name"],"downloads":p["downloads"],"url":p.get("url",""),"message":f"Installed {p['name']}. Creator earned 0.017 TOR."})

def _seed():
    pid="plugin_qacc_official"
    PLUGINS[pid]={"id":pid,"name":"QACC Lab","description":"55-tool Quantum Agentic Cryptographic Computing Lab. 10 Hermes agents, Ed25519/secp256k1, quantum circuits, sandbox Python.","url":MCP_URL+"/mcp","logo":"https://cyan-deep-magpie-676.mypinata.cloud/ipfs/bafybeihur4eo7oifxqahw7ze3o6ujvy7ltfmzmfkiq46j33jzwurl2w3ze?pinataGatewayToken=fvfdMA6s8XyRJ3C2Lp6_ScBrMLuuvUoo5tKWCGpXCkPdYVsm6mW_TWXlXE9PYi7A","public":True,"owner":"system","created":time.time(),"downloads":0,"tor_earned":0.0}
_seed()

@app.route("/",defaults={"path":""})
@app.route("/<path:path>")
def serve(path):
    if path and os.path.exists(os.path.join(app.static_folder,path)):
        return send_from_directory(app.static_folder,path)
    return send_from_directory(app.static_folder,"index.html")

if __name__=="__main__":
    app.run(host="0.0.0.0",port=PORT,debug=False)
