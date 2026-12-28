"""MCP client for the QACC Lab.

The Lab talks to eight independent MCP servers over the Streamable HTTP
transport.  Two details of that transport decide whether a server
answers at all, and both were wrong in the Lab's first probe:

  * the client must send ``Accept: application/json, text/event-stream``
    -- QAC Vault Lab answers 406 Not Acceptable to ``application/json``
    alone, because the transport may answer with either media type;
  * the client must run the ``initialize`` handshake and carry the
    ``mcp-session-id`` it returns on every later request -- QAC Vault
    Lab answers 400 "Missing session ID" without it.

The tool count is read from ``tools/list``, not scraped out of a health
payload.  The servers disagree about what a health payload contains --
Quantum Revertic publishes no count at all, and QAC Vault Lab has no
health tool -- so ``tools/list`` is the only answer every server gives
and the only one that means "tool count".

Nothing here raises out of the public methods: a caller gets a
``(payload, error)`` pair, because one sick server must not take the
Lab down with it.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "qacc-lab", "version": "1.0"}
ACCEPT = "application/json, text/event-stream"

#: Status tools, in the order they are preferred when a plugin does not
#: name one itself.  Every entry is read-only.
HEALTH_TOOLS = ("getHealth", "get_server_info", "server_status", "server_info",
                "server_health", "health", "status", "ledger_stats")


def _parse_body(raw: bytes, content_type: str) -> Optional[Dict[str, Any]]:
    """The JSON-RPC object in a response body.

    The transport answers with ``application/json`` or with
    ``text/event-stream`` (Server-Sent Events).  An SSE body carries the
    same JSON-RPC object on a ``data:`` line, so both are read here.
    """
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return None
    if "text/event-stream" in (content_type or ""):
        found = None
        for line in text.splitlines():
            if line.startswith("data:"):
                chunk = line[5:].strip()
                if not chunk:
                    continue
                try:
                    found = json.loads(chunk)
                except ValueError:
                    continue
        return found
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def unwrap_result(result: Any) -> Any:
    """The payload inside a ``tools/call`` result.

    A tool answers with ``content: [{"type": "text", "text": "<json>"}]``
    and sometimes with ``structuredContent``.  The text is parsed as JSON
    when it can be, so the caller sees the same shape it would see from
    a direct HTTP call.
    """
    if not isinstance(result, dict):
        return result
    content = result.get("content")
    if isinstance(content, list):
        text = "".join(x.get("text", "") for x in content if isinstance(x, dict))
        if not text.strip():
            return result
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    return result


class MCPClient:
    """One MCP server over Streamable HTTP."""

    def __init__(self, url: str, token: Optional[str] = None, timeout: int = 60):
        self.url = (url or "").rstrip("/")
        self.token = (token or "").strip()
        self.timeout = timeout
        self.session_id: Optional[str] = None
        self.server_info: Dict[str, Any] = {}
        self.protocol_version: Optional[str] = None
        self.last_error: Optional[str] = None
        # Three of the eight servers are sessionless: they answer
        # ``initialize`` without handing back an ``mcp-session-id``.  The
        # handshake still has to run exactly once, so the fact that it ran
        # is tracked separately from the session id.
        self._initialized = False

    # ---- transport --------------------------------------------------
    def _post(self, payload: Dict[str, Any], session_id: Optional[str],
              timeout: Optional[int] = None
              ) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
        """One JSON-RPC POST.  Returns (object, session_id, error)."""
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": ACCEPT}
        if session_id:
            headers["mcp-session-id"] = session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        request = urllib.request.Request(self.url, data=data, method="POST",
                                         headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as r:
                raw = r.read()
                ctype = r.headers.get("Content-Type", "")
                new_session = (r.headers.get("mcp-session-id")
                               or r.headers.get("Mcp-Session-Id"))
        except urllib.error.HTTPError as e:
            try:
                body = e.read()[:300].decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - the status code is the evidence
                body = ""
            return None, None, "HTTP %s %s" % (e.code, body.strip()[:220])
        except Exception as e:  # noqa: BLE001 - reported, never raised
            return None, None, "%s: %s" % (type(e).__name__, e)
        return _parse_body(raw, ctype), new_session, None

    # ---- handshake --------------------------------------------------
    def initialize(self) -> Tuple[bool, Optional[str]]:
        """The transport handshake.  Returns (ok, error)."""
        payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": PROTOCOL_VERSION,
                              "capabilities": {},
                              "clientInfo": CLIENT_INFO}}
        obj, session, err = self._post(payload, None)
        if err:
            return False, err
        if not isinstance(obj, dict) or "error" in obj:
            return False, "initialize refused: %s" % json.dumps(
                (obj or {}).get("error"))[:200]
        result = obj.get("result") or {}
        self.server_info = result.get("serverInfo") or {}
        self.protocol_version = result.get("protocolVersion") or PROTOCOL_VERSION
        self.session_id = session or None
        self._initialized = True
        self.last_error = None
        # The notification is required by the transport and is answered
        # with 202 and an empty body, which is not JSON.
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"},
                   self.session_id)
        return True, None

    def _ensure_session(self) -> Optional[str]:
        """Handshake once.  Returns the session id, or None when the server
        is sessionless (which is a legitimate answer, not a failure)."""
        if not self._initialized:
            ok, err = self.initialize()
            if not ok:
                self.last_error = err
                return None
        return self.session_id

    def request(self, method: str, params: Optional[Dict[str, Any]] = None,
                req_id: int = 2) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """One JSON-RPC request on this session.  Returns (result, error)."""
        session = self._ensure_session()
        if not self._initialized:
            return None, self.last_error or "handshake failed"
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method,
                   "params": params or {}}
        obj, session, err = self._post(payload, session)
        if err and session:
            # A server may drop a session between requests.  Re-handshake
            # once and retry before reporting the failure, so an expired
            # session is not mistaken for a dead server.
            self.session_id = None
            self._initialized = False
            session = self._ensure_session()
            if not self._initialized:
                return None, err
            obj, session, err = self._post(payload, session)
        if err:
            return None, err
        if not isinstance(obj, dict):
            return None, "no JSON-RPC response"
        if "error" in obj:
            return None, "JSON-RPC error: %s" % json.dumps(obj["error"])[:220]
        return obj.get("result"), None

    # ---- calls ------------------------------------------------------
    def envelope(self, method: str, params: Optional[Dict[str, Any]] = None,
                 req_id: int = 2) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """One JSON-RPC request, keeping the whole envelope.

        A caller that has to tell "the server refused the call" from "the
        server ran the call and the tool failed" needs the envelope, not
        just its result.  Returns (envelope, error); the error is set
        only when the transport itself failed.
        """
        session = self._ensure_session()
        if not self._initialized:
            return None, self.last_error or "handshake failed"
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method,
                   "params": params or {}}
        obj, session, err = self._post(payload, session)
        if err and session:
            self.session_id = None
            self._initialized = False
            session = self._ensure_session()
            if not self._initialized:
                return None, err
            obj, session, err = self._post(payload, session)
        if err:
            return None, err
        if not isinstance(obj, dict):
            return None, "no JSON-RPC response"
        return obj, None

    def list_tools(self) -> Tuple[List[str], Optional[str]]:
        """The server's own tool names.  Returns (names, error)."""
        result, err = self.request("tools/list", {}, req_id=2)
        if err:
            return [], err
        tools = (result or {}).get("tools") or []
        return [t.get("name") for t in tools if isinstance(t, dict)], None

    def call(self, tool: str, args: Optional[Dict[str, Any]] = None
             ) -> Tuple[Any, Optional[str]]:
        """Call one tool.  Returns (payload, error)."""
        result, err = self.request("tools/call",
                                   {"name": tool, "arguments": args or {}},
                                   req_id=3)
        if err:
            return None, err
        return unwrap_result(result), None

    def health_tool(self, declared: Optional[str] = None
                    ) -> Tuple[Optional[str], List[str], Optional[str]]:
        """The status tool to call.

        A plugin may name its own; otherwise the server's tool list is
        searched for a read-only status tool.  A declared name is a
        preference, not a constraint: if the server does not publish it,
        the search still runs, because a missing status tool must not be
        reported as a broken server.  Returns (tool, names, error).
        """
        names, err = self.list_tools()
        if err:
            return None, [], err
        if declared and declared in names:
            return declared, names, None
        for candidate in HEALTH_TOOLS:
            if candidate in names:
                return candidate, names, None
        return None, names, None


def probe(url: str, token: Optional[str] = None, health_tool: Optional[str] = None,
          timeout: int = 60) -> Dict[str, Any]:
    """Handshake one server and report what it actually serves.

    The tool count comes from ``tools/list`` and the status payload from
    a real tool call, so a pass means the server answered the transport
    and then answered a question -- not merely that a port was open.

    The ``stage`` field says how far the probe got: ``handshake``,
    ``tools/list``, ``status`` or ``ok``.  It is what separates "the
    server is down" from "the server is up but its status tool is not".
    """
    client = MCPClient(url, token=token, timeout=timeout)
    started = time.time()
    ok, err = client.initialize()
    if not ok:
        return {"ok": False, "stage": "handshake", "error": err or "handshake failed",
                "tools": 0, "tool_names": [], "server_info": {}, "elapsed": 0.0}
    tool, names, err = client.health_tool(health_tool)
    if err:
        return {"ok": False, "stage": "tools/list", "error": err, "tools": 0,
                "tool_names": [], "server_info": client.server_info,
                "elapsed": round(time.time() - started, 2)}
    payload: Any = None
    if tool:
        payload, call_err = client.call(tool, {})
        if call_err:
            return {"ok": False, "stage": "status", "error": call_err,
                    "tools": len(names), "tool_names": names,
                    "health_tool": tool, "payload": None,
                    "server_info": client.server_info,
                    "elapsed": round(time.time() - started, 2)}
    return {"ok": True, "stage": "ok", "error": None, "tools": len(names),
            "tool_names": names, "health_tool": tool, "payload": payload,
            "server_info": client.server_info,
            "elapsed": round(time.time() - started, 2)}
