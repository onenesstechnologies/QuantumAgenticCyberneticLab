"""Live check of the plugin marketplace, in-process or against a deployment.

Register, verify all eight plugins from their own ``tools/list``, install
one, then call the installed plugin's own tool through the same proxy the
dashboard uses -- so "installed" is measured by the server answering, not
by a counter.  The payout is exercised for real and the creator's on-chain
balance is read before and after, because "the install said it paid" and
"the money moved" are different claims.

The failure paths are exercised through the marketplace's own API: a
plugin with no wallet, a plugin with an address that is not a TOR address,
and a plugin pointing at a port nothing listens on.  Each throwaway is
published, installed against, and withdrawn again.

Usage::

    python labcheck.py                        # boot the Lab in-process
    python labcheck.py https://www.qaclab.fun # check the deployment
    LABCHECK_BASE=https://www.qaclab.fun python labcheck.py

Locally, set TOR_PAYOUT_SECRET_KEY (and TOR_PAYOUT_ADDRESS) to exercise
the payout.  Against a deployment the same secret has to be set on Render;
a deployment without it still installs and says honestly that it could
not pay, which is the point of the payout checks.

Set LABCHECK_ACCEPT=1 to also drive the QACB self-test and six-check
acceptance endpoints.  Those write findings to QACB's Discovery Board,
which is what they are for, so they are opt-in and repeated runs do not
fill the board.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import wsgiref.simple_server

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from qacc import payout

#: The tool counts the eight servers publish, read from a live tools/list.
EXPECTED = {
    "plugin_qacc_core": 75,
    "plugin_qaccs_security": 193,
    "plugin_qacb_official": 30,
    "plugin_qacp_power": 62,
    "plugin_qacms_materials": 62,
    "plugin_qacd_decryption": 20,
    "plugin_quantum_revertic": 146,
    "plugin_qac_vault_lab": 24,
}

FEE = 0.017
NOT_A_WALLET = "NOT-A-WALLET"
DEAD_URL = "http://127.0.0.1:1/mcp"

PASS = "\033[32mPASS\033[0m"
FAIL = "\033[31mFAIL\033[0m"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)))
    print("  %s  %-46s %s" % (PASS if ok else FAIL, name, str(detail)[:110]))
    return bool(ok)


def call(base, path, method="GET", token=None, body=None, timeout=300):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Session-Token"] = token
    request = urllib.request.Request(base + path, data=data, method=method,
                                     headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except Exception:  # noqa: BLE001
            return exc.code, {}
    except Exception as exc:  # noqa: BLE001
        return 0, {"_error": "%s: %s" % (type(exc).__name__, exc)}


def get_html(base, path, timeout=60):
    """Fetch a page and return (status, text) without assuming JSON.

    The JSON helper cannot read an HTML page -- it would report 200 with an
    empty body, which is the kind of silent pass this suite exists to
    avoid.
    """
    request = urllib.request.Request(base + path,
                                     headers={"Accept": "text/html"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - reported as a failure
        return 0, "%s: %s" % (type(exc).__name__, exc)


def serve(app, port):
    server = wsgiref.simple_server.make_server("127.0.0.1", port, app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server



def publish(base, token, name, wallet="", url=""):
    """Publish a throwaway plugin through the marketplace API."""
    status, body = call(base, "/api/plugins", "POST", token=token,
                        body={"name": name, "description": "labcheck throwaway",
                              "url": url, "tor_wallet": wallet, "public": True})
    return body.get("plugin") or {}


def withdraw(base, token, pid):
    """Take a throwaway plugin back down again."""
    if not pid:
        return False
    status, body = call(base, "/api/plugins/%s" % pid, "DELETE", token=token)
    return status == 200 and body.get("ok") is True


def check_docs(base):
    """``/docs`` answers 200 with its own content.

    The page returned 404 because ``static_url_path=''`` makes Flask
    register its own ``/<path:filename>`` rule before the catch-all, so the
    request matched the static handler, found no ``static/docs`` file and
    was refused -- the catch-all never ran.  Nothing in this suite looked
    at the page, which is why the regression shipped.

    A bare 200 is not enough either: the catch-all serves index.html for
    any unknown path, so "200" alone cannot tell a docs page from the
    dashboard.  The check demands the page's own text.
    """
    print("\n1b. the documentation page")
    status, page = get_html(base, "/docs")
    check("/docs answers 200", status == 200, "HTTP %s" % status)
    check("/docs is the docs page, not the dashboard",
          "QACC Lab documentation" in page and "Install and pay" in page,
          "%d bytes" % len(page))


def check_session(base):
    print("\n1. session")
    status, body = call(base, "/api/auth/register", "POST",
                        body={"username": "labcheck-%d" % int(time.time()),
                              "password": "pw"})
    token = body.get("token")
    check("register a session", status == 200 and bool(token), body.get("message"))
    return token


def check_plugins(base):
    print("\n2. plugin list")
    status, body = call(base, "/api/plugins")
    plugins = body.get("plugins") or []
    ids = {p.get("id") for p in plugins}
    missing = sorted(set(EXPECTED) - ids)
    check("the eight seeded plugins are published", status == 200 and not missing,
          "got %d listings, missing %s" % (len(plugins), missing or "none"))
    wallets = [p for p in plugins if (p.get("tor_wallet") or "").strip()]
    check("every seeded plugin has a creator wallet", len(wallets) == len(EXPECTED),
          "%d of %d listings carry a wallet" % (len(wallets), len(EXPECTED)))
    return plugins


def check_verify_all(base, token):
    print("\n3. verify every plugin (live handshake + tools/list)")
    status, body = call(base, "/api/plugins/verify", "POST", token=token)
    rows = {r["id"]: r for r in (body.get("results") or [])}
    check("the verify endpoint answers", status == 200, "status=%s" % status)
    for pid, count in EXPECTED.items():
        row = rows.get(pid) or {}
        check("%-30s %3d tools" % (pid, count),
              row.get("tools") == count and row.get("ok") is True,
              "got %s, expected %s, stage=%s"
              % (row.get("tools"), count, row.get("stage")))
    check("every plugin passes", body.get("ok") is True,
          "%s/%s verified" % (body.get("verified"), body.get("plugins")))


def check_single(base, token):
    print("\n4. one plugin verified on its own")
    status, row = call(base, "/api/plugins/plugin_qac_vault_lab/verify", "POST",
                       token=token)
    check("the Vault Lab verifies by itself",
          status == 200 and row.get("tools") == 24 and row.get("ok") is True,
          "tools=%s ok=%s stage=%s" % (row.get("tools"), row.get("ok"),
                                       row.get("stage")))


def check_dead_server(base, token):
    print("\n5. a dead server reports an error instead of taking the Lab down")
    plugin = publish(base, token, "Labcheck Dead Server", url=DEAD_URL)
    pid = plugin.get("id")
    status, row = (call(base, "/api/plugins/%s/verify" % pid, "POST", token=token)
                   if pid else (0, {}))
    check("a dead server is reported, not fatal",
          status == 200 and row.get("ok") is False and bool(row.get("stage")),
          "stage=%s" % row.get("stage"))
    check("the dead-server plugin was withdrawn", withdraw(base, token, pid), pid)



def check_install_and_run(base, token, plugins):
    print("\n6. install pays the creator")
    core = next((p for p in plugins if p.get("id") == "plugin_qacc_core"), {})
    creator = (core.get("tor_wallet") or "").strip()
    before = payout.balance(creator) if creator else None
    status, installed = call(base, "/api/plugins/plugin_qacc_core/install", "POST",
                             token=token)
    check("the install succeeds", status == 200 and installed.get("ok") is True,
          installed.get("message"))
    check("the creator was paid on the chain", installed.get("paid") is True,
          "txid=%s error=%s" % (installed.get("txid"), installed.get("payout_error")))
    check("the download counter moved", (installed.get("downloads") or 0) >= 1,
          "downloads=%s" % installed.get("downloads"))
    # "paid" is what the install claims; the balance is what the chain says.
    after = payout.balance(creator) if creator else None
    moved = (before is not None and after is not None
             and abs((after - before) - FEE) < 1e-9)
    check("the fee arrived in the creator's wallet", moved,
          "%s -> %s TOR" % (before, after))

    print("\n6b. the installed plugins run")
    status, run = call(base, "/api/lab/tool", "POST", token=token,
                       body={"tool": "getHealth", "args": {},
                             "url": installed.get("url") or ""})
    check("QACC answers getHealth after install",
          status == 200 and run.get("ok") is True and run.get("tools") == 75,
          "ok=%s tools=%s version=%s" % (run.get("ok"), run.get("tools"),
                                         run.get("version")))
    vault = next((p for p in plugins if p.get("id") == "plugin_qac_vault_lab"), {})
    status, run = call(base, "/api/lab/tool", "POST", token=token,
                       body={"tool": "ledger_stats", "args": {},
                             "url": vault.get("url") or ""})
    check("the Vault Lab runs ledger_stats after install",
          status == 200 and isinstance(run, dict) and "error" not in run,
          str(run)[:110])


def check_payout_refusals(base, token):
    print("\n7. a plugin with no wallet installs without a payout")
    plugin = publish(base, token, "Labcheck No Wallet")
    pid = plugin.get("id")
    status, installed = (call(base, "/api/plugins/%s/install" % pid, "POST",
                              token=token) if pid else (0, {}))
    check("install works with no wallet",
          status == 200 and installed.get("paid") is False
          and not installed.get("payout_error"), installed.get("message"))
    check("the no-wallet plugin was withdrawn", withdraw(base, token, pid), pid)

    print("\n8. an invalid wallet is refused, not paid")
    plugin = publish(base, token, "Labcheck Bad Wallet", NOT_A_WALLET)
    pid = plugin.get("id")
    # The publish still goes through -- the creator is told at publish time
    # that the address will not be paid, rather than at install time.
    check("publishing reports the wallet is not payable",
          plugin.get("wallet_valid") is False,
          "wallet_valid=%s" % plugin.get("wallet_valid"))
    status, installed = (call(base, "/api/plugins/%s/install" % pid, "POST",
                              token=token) if pid else (0, {}))
    check("a bad wallet is not paid",
          status == 200 and installed.get("paid") is False
          and bool(installed.get("payout_error")),
          installed.get("payout_error"))
    check("the bad-wallet plugin was withdrawn", withdraw(base, token, pid), pid)


def check_refusals(lab, vault_url):
    """The in-process half: how a refused tool call is read, per server.

    Only the local run can do this, because it reads the JSON-RPC envelope
    directly; no endpoint hands a raw envelope back.
    """
    print("\n9. a refused tool call is read in every shape")
    # QACC answers 200 with the error inside content[0].text and no
    # isError; QAC Vault Lab sets result.isError; a dead server only fails
    # the transport.  The first two are handled refusals, the third is not.
    refusal = lab._tool_error(lab._rpc(
        "tools/call", {"name": "definitely_not_a_tool", "arguments": {}}))
    check("QACC refusal is read from the content text",
          refusal["handled"] and refusal["content_error"]
          and not refusal["isError"] and not refusal["transport_error"],
          refusal["text"].replace("\n", " ")[:90])
    refusal = lab._tool_error(lab._rpc(
        "tools/call", {"name": "definitely_not_a_tool", "arguments": {}},
        vault_url or ""))
    check("Vault Lab refusal is read from result.isError",
          refusal["handled"] and refusal["isError"]
          and not refusal["transport_error"],
          refusal["text"][:90])


def check_acceptance(base, token, qacc_url):
    if os.environ.get("LABCHECK_ACCEPT", "0") != "1":
        return
    print("\n10. the QACB checks go to QACB (records findings on its board)")
    # Both buttons post an empty url.  The checks name QACB's own tools, so
    # the endpoint must resolve that to QACB; resolving it to the Lab's
    # default QACC would report 3/6 for a healthy server.
    status, rec = call(base, "/api/lab/selftest", "POST", token=token, body={})
    check("the QACB self-test passes 5/5",
          status == 200 and rec.get("ok") is True
          and rec.get("passed") == rec.get("total") == 5,
          "passed=%s/%s url=%s" % (rec.get("passed"), rec.get("total"),
                                   rec.get("mcp_url")))
    status, rec = call(base, "/api/lab/accept", "POST", token=token,
                       body={"build_id": "labcheck"})
    check("acceptance reaches the QACB server",
          status == 200 and "qacb-mcp" in str(rec.get("url")), rec.get("url"))
    check("acceptance passes 6/6 on QACB",
          rec.get("ok") is True and rec.get("passed") == rec.get("total") == 6,
          "passed=%s/%s" % (rec.get("passed"), rec.get("total")))
    status, again = call(base, "/api/lab/accept/%s" % rec.get("run_id", ""),
                         token=token)
    check("the acceptance run is retrievable",
          status == 200 and again.get("run_id") == rec.get("run_id"),
          "run_id=%s" % rec.get("run_id"))

    print("\n11. acceptance reads the QACC refusal shape")
    status, rec = call(base, "/api/lab/accept", "POST", token=token,
                       body={"url": qacc_url, "build_id": "labcheck-qacc"})
    by_name = {c["check"]: c for c in (rec.get("checks") or [])}
    refusal = by_name.get("invalid_request_handled") or {}
    check("acceptance scores the QACC refusal as handled",
          status == 200 and refusal.get("ok") is True
          and "content_error=True" in refusal.get("detail", ""),
          refusal.get("detail", "")[:110])


def check_common(base):
    """Everything that needs nothing but the HTTP API."""
    check_docs(base)
    token = check_session(base)
    plugins = check_plugins(base)
    check_verify_all(base, token)
    check_single(base, token)
    check_dead_server(base, token)
    check_install_and_run(base, token, plugins)
    check_payout_refusals(base, token)
    qacc_url = next((p.get("url") for p in plugins
                     if p.get("id") == "plugin_qacc_core"), "")
    check_acceptance(base, token, qacc_url)
    return token, plugins

    refusal = lab._tool_error(lab._rpc(
        "tools/call", {"name": "definitely_not_a_tool", "arguments": {}},
        DEAD_URL))
    check("a dead server is not a handled refusal",
          refusal["handled"] is False and refusal["transport_error"],
          refusal["text"][:90] or "transport error reported")


def report():
    failed = [r for r in RESULTS if not r[1]]
    print("\n%d/%d checks passed" % (len(RESULTS) - len(failed), len(RESULTS)))
    if failed:
        print("\nfailures:")
        for name, _, detail in failed:
            print("  - %s: %s" % (name, detail))
    return 1 if failed else 0


def local():
    import app as lab

    port = int(os.environ.get("LABCHECK_PORT", "8731"))
    server = serve(lab.app, port)
    base = "http://127.0.0.1:%d" % port
    time.sleep(0.4)
    token, plugins = check_common(base)
    vault_url = next((p.get("url") for p in plugins
                      if p.get("id") == "plugin_qac_vault_lab"), "")
    check_refusals(lab, vault_url)
    server.shutdown()
    return report()


def live(base):
    print("deployment: %s" % base)
    check_common(base)
    # The refusal-shape check reads raw JSON-RPC envelopes, which only the
    # in-process run can reach; both shapes are still covered live by the
    # verified handshake of both servers in section 3.
    print("\n9. refused tool calls are read in every shape "
          "(local run only -- no endpoint returns a raw envelope)")
    return report()


def main(argv):
    base = (os.environ.get("LABCHECK_BASE")
            or (argv[1] if len(argv) > 1 else "")).strip().rstrip("/")
    return live(base) if base else local()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

