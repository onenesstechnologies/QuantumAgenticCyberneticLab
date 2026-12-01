"""Server-side Ollama model gateway for the QACC Lab.

Facts from the live probe (2026-12-01, https://ollama.com):
  * Both configured models are *thinking* models. A small num_predict is eaten
    entirely by the thinking channel and `content` comes back empty while HTTP
    is 200. An empty content string is therefore a hard failure, retried with a
    larger budget -- never recorded as an agent result.
  * The API key never leaves the server process, is never logged, and is
    redacted from every string this module returns.
  * Every response records the model echo, eval counts and latency so a replay
    can prove which model answered.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_BASE = "https://ollama.com"
MODEL_A_DEFAULT = "deepseek-v4.1-flash:cloud"
MODEL_B_DEFAULT = "glm-5.3-flash:cloud"
MIN_PREDICT = int(os.environ.get("OLLAMA_MIN_PREDICT", "768"))
MAX_ATTEMPTS = 3


class Gateway:
    def __init__(self, base_url: str | None = None, api_key: str | None = None,
                 model_a: str | None = None, model_b: str | None = None,
                 timeout: int = 240):
        self.base = (base_url or os.environ.get("OLLAMA_BASE_URL") or DEFAULT_BASE).rstrip("/")
        self._key = (api_key if api_key is not None
                     else os.environ.get("OLLAMA_API_KEY", "")).strip()
        self.model_a = model_a or os.environ.get("MODEL_A") or MODEL_A_DEFAULT
        self.model_b = model_b or os.environ.get("MODEL_B") or MODEL_B_DEFAULT
        self.timeout = timeout
        self.calls = 0
        self.live_calls = 0
        self.stub_calls = 0

    def configured(self) -> bool:
        return bool(self._key)

    def redact(self, text: str) -> str:
        s = "" if text is None else str(text)
        if self._key:
            s = s.replace(self._key, "<redacted-ollama-key>")
        for env in ("DEEPSEEK_API_KEY", "RENDER_API_KEY", "GITHUB_TOKEN"):
            v = os.environ.get(env, "")
            if v and len(v) > 8:
                s = s.replace(v, "<redacted-%s>" % env.lower())
        return s

    def describe(self) -> dict:
        return {"base_url": self.base, "model_a": self.model_a,
                "model_b": self.model_b, "key_present": bool(self._key),
                "key_len": len(self._key), "min_predict": MIN_PREDICT,
                "timeout_s": self.timeout}

    def models_for_pool(self) -> dict:
        return {"A": self.model_a, "B": self.model_b}

    # ---- live call -----------------------------------------------------
    def complete(self, model: str, prompt: str, system: str = "",
                 temperature: float = 0.0, seed: int = 0,
                 num_predict: int | None = None, json_mode: bool = False) -> dict:
        """One completion. Returns a provenance-carrying dict; never raises."""
        if not self._key:
            return {"ok": False, "error": "no_api_key", "content": "",
                    "model_requested": model, "stub": True}

        messages = ([{"role": "system", "content": system}] if system else [])
        messages.append({"role": "user", "content": prompt})
        budget = int(num_predict or MIN_PREDICT)
        last = {"ok": False, "error": "not_attempted", "content": "",
                "model_requested": model, "stub": False}

        for attempt in range(MAX_ATTEMPTS):
            payload = {"model": model, "messages": messages, "stream": False,
                       "options": {"temperature": temperature,
                                   "seed": int(seed), "num_predict": budget}}
            if json_mode:
                payload["format"] = "json"
            req = urllib.request.Request(
                self.base + "/api/chat", data=json.dumps(payload).encode(),
                method="POST",
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + self._key,
                         "Accept": "application/json"})
            t0 = time.time()
            self.calls += 1
            self.live_calls += 1
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    raw = r.read()
                    status = r.status
                j = json.loads(raw)
                msg = j.get("message") or {}
                content = (msg.get("content") or "").strip()
                thinking = msg.get("thinking") or ""
                rec = {"ok": bool(content), "content": content,
                       "error": None if content else "empty_content",
                       "model_requested": model, "model_echo": j.get("model"),
                       "done_reason": j.get("done_reason"),
                       "thinking_chars": len(thinking),
                       "eval_count": j.get("eval_count"),
                       "prompt_eval_count": j.get("prompt_eval_count"),
                       "total_duration_ns": j.get("total_duration"),
                       "latency_s": round(time.time() - t0, 3),
                       "http_status": status, "attempt": attempt + 1,
                       "num_predict": budget, "seed": int(seed),
                       "temperature": temperature, "stub": False}
                if rec["ok"]:
                    return rec
                last = rec
                budget = min(budget * 2, 8192)  # thinking ate the budget
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8", "replace")[:400]
                except Exception:  # noqa: BLE001
                    pass
                last = {"ok": False, "error": "http_%s" % e.code,
                        "detail": self.redact(detail), "content": "",
                        "model_requested": model, "http_status": e.code,
                        "latency_s": round(time.time() - t0, 3),
                        "attempt": attempt + 1, "stub": False}
                if e.code in (400, 401, 403, 404):
                    return last
                time.sleep(min(2 ** attempt, 6))
            except Exception as e:  # noqa: BLE001
                last = {"ok": False, "error": type(e).__name__,
                        "detail": self.redact(str(e))[:300], "content": "",
                        "model_requested": model,
                        "latency_s": round(time.time() - t0, 3),
                        "attempt": attempt + 1, "stub": False}
                time.sleep(min(2 ** attempt, 6))
        return last

    def stub(self, model: str, prompt: str, reason: str = "load_test_stub") -> dict:
        """Explicitly labelled stub, used only for scheduler load tests."""
        self.calls += 1
        self.stub_calls += 1
        return {"ok": True, "content": "STUB", "model_requested": model,
                "model_echo": "stub", "error": None, "stub": True,
                "label": reason, "latency_s": 0.0, "thinking_chars": 0}


def from_env(**kw) -> Gateway:
    return Gateway(base_url=kw.get("base_url"), api_key=kw.get("api_key"),
                   model_a=kw.get("model_a"), model_b=kw.get("model_b"),
                   timeout=int(kw.get("timeout", 240)))
