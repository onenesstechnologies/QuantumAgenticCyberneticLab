"""End-to-end test of the QACC chatbox app (local Flask, real DeepSeek)."""
import io, json, os, subprocess, sys, time, urllib.request, urllib.error

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

env_path = r'D:\ONENESS_QUANTUM_AGENTS_V2\.env'
if not os.path.exists(env_path):
    print('SKIP: local .env with DEEPSEEK_API_KEY not found at ' + env_path)
    print('This is a local dev test; set DEEPSEEK_API_KEY in the environment instead.')
    sys.exit(0)
vals = {}
with io.open(env_path, encoding='utf-8') as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")

PORT = 10099
os.environ['PORT'] = str(PORT)
os.environ['DEEPSEEK_API_KEY'] = vals.get('DEEPSEEK_API_KEY', '')
os.environ['DEEPSEEK_BASE_URL'] = vals.get('DEEPSEEK_BASE_URL', 'https://api.deepseek.com')
os.environ['DEEPSEEK_MODEL'] = 'deepseek-flash'
os.environ['MCP_URL'] = 'http://127.0.0.1:1'   # force MCP failure -> exercise fallback path

sys.path.insert(0, os.getcwd())
import app as appmod

proc = subprocess.Popen([sys.executable, '-c',
    'import app; app.app.run(port=%d, threaded=True)' % PORT],
    env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
root = 'http://127.0.0.1:%d' % PORT
TOKEN = {'v': None}
ok = True


def req(path, payload=None, method=None, auth=True):
    h = {'Content-Type': 'application/json'}
    if auth and TOKEN['v']:
        h['X-Session-Token'] = TOKEN['v']
    data = json.dumps(payload).encode() if payload is not None else None
    r = urllib.request.Request(root + path, data=data, headers=h,
                               method=method or ('POST' if data else 'GET'))
    try:
        with urllib.request.urlopen(r, timeout=150) as resp:
            return json.loads(resp.read()), resp.status
    except urllib.error.HTTPError as e:
        return json.loads(e.read() or b'{}'), e.code


def check(label, cond, extra=''):
    global ok
    print(('PASS ' if cond else 'FAIL ') + label + ((' -> ' + str(extra)[:150]) if extra else ''))
    if not cond:
        ok = False


try:
    for _ in range(60):
        try:
            urllib.request.urlopen(root + '/', timeout=2).read()
            break
        except Exception:
            time.sleep(0.25)

    r, s = req('/api/auth/register', {'username': 'tester', 'password': 'pw', 'promo': 'ANON'}, auth=False)
    TOKEN['v'] = r.get('token')
    check('register with ANON', s == 200 and r.get('unlimited') is True, {k: r.get(k) for k in ('unlimited', 'message')})

    r, s = req('/api/chat', {'message': 'What is Grover\u2019s algorithm in one sentence?'})
    txt = r.get('text') or ''
    check('chat status 200', s == 200)
    check('chat agent label almo', r.get('agent') == 'almo', r.get('agent'))
    check('chat label Almo 0.1', r.get('label') == 'Almo 0.1', r.get('label'))
    check('chat source deepseek', r.get('source') == 'deepseek', r.get('source'))
    check('chat returns clean text, no JSON', txt and not txt.lstrip().startswith('{') and len(txt) > 40, txt[:120])

    r2, s2 = req('/api/chat', {'message': 'And how does it compare to Shor?'})
    check('chat keeps history (2nd turn)', s2 == 200 and (r2.get('text') or ''), (r2.get('text') or '')[:80])

    r, s = req('/api/chat', {'message': 'State the Ed25519 curve form.', 'agent': 'hypatia'})
    check('chat persona hypatia', r.get('agent') == 'hypatia' and r.get('label') == 'Hypatia', r.get('label'))
    check('hypatia has content', (r.get('text') or '').strip() != '', (r.get('text') or '')[:80])

    r, s = req('/api/captain', {'message': 'Name the curve order of secp256k1 in one line.'})
    check('legacy /api/captain answers (no 502)',
          s == 200 and (r.get('text') or '').strip() != '', (s, (r.get('text') or '')[:90]))
    check('/api/captain labels Almo 0.1', r.get('label') == 'Almo 0.1', r.get('label'))

    r, s = req('/api/captain', {'objective': 'What is a GHZ state?', 'entity': 'agent:euclid'})
    check('/api/captain maps objective/entity',
          s == 200 and r.get('agent') == 'euclid', (s, r.get('agent')))

    r, s = req('/api/sessions/history')
    hist = r.get('history', [])
    check('session history >= 5 msgs', len(hist) >= 5, len(hist))
    check('history has assistant rows', any(m['role'] == 'assistant' for m in hist))

    r, s = req('/api/files', {'name': 'notes.txt', 'content': 'hello lab', 'type': 'text/plain'})
    fid = (r.get('file') or {}).get('id') or r.get('id')
    check('file create', s in (200, 201) and fid, r)
    r, s = req('/api/files')
    check('file list', any(f['name'] == 'notes.txt' for f in r.get('files', [])), len(r.get('files', [])))
    r, s = req('/api/files/' + str(fid), method='DELETE')
    check('file delete', s in (200, 204), r)
    r, s = req('/api/files')
    check('file gone', not any(f['name'] == 'notes.txt' for f in r.get('files', [])))

    r, s = req('/api/discoveries', {'title': 'Grover speedup', 'summary': 'quadratic', 'tags': ['quantum']})
    did = (r.get('discovery') or {}).get('id') or r.get('id')
    check('discovery create', s in (200, 201) and did, r)
    r, s = req('/api/discoveries')
    lst = r.get('discoveries', [])
    check('discovery list', any(d.get('title') == 'Grover speedup' for d in lst), len(lst))
    r, s = req('/api/discoveries/all')
    check('discoveries/all ok', s == 200)
    if did:
        r, s = req('/api/discoveries/' + did, {'title': 'Grover speedup v2'}, method='PATCH')
        check('discovery patch', s == 200, r)
        r, s = req('/api/discoveries/' + did, method='DELETE')
        check('discovery delete', s in (200, 204), r)

    r, s = req('/api/plugins', {'name': 'test-plugin', 'description': 'demo',
                                'tor_wallet': 'TORwallet123', 'public': True})
    check('plugin publish', s in (200, 201), r)
    pid = (r.get('plugin') or {}).get('id')
    r, s = req('/api/plugins')
    pl = r.get('plugins', [])
    check('plugin listed (public)', any(p.get('name') == 'test-plugin' for p in pl), [p.get('name') for p in pl])
    check('plugin wallet stored',
          any(p.get('tor_wallet') == 'TORwallet123' for p in pl), 'checking tor_wallet round-trip')
    if pid:
        r, s = req('/api/plugins/' + pid + '/install', {})
        # 'TORwallet123' is not a real TOR address, so the payout must be
        # refused and the refusal must be reported.  The old code answered
        # paid=True here without moving any money.
        check('plugin install counts the download',
              s == 200 and r.get('ok') is True and r.get('downloads') == 1, r)
        check('plugin install refuses to pay an invalid wallet',
              r.get('paid') is False and bool(r.get('payout_error')), r)

    r, s = req('/api/subscription', auth=False)
    check('subscription price/tor', s == 200 and 'price_tor' in r, {k: r.get(k) for k in ('price_usd', 'price_tor')})
finally:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()

print('\nRESULT:', 'ALL PASS' if ok else 'FAILURES PRESENT')
sys.exit(0 if ok else 1)
