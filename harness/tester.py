"""
Test and Verification Suite for free-codex-fallback
Permite testar individualmente ou em conjunto qualquer um dos modelos e fallbacks configurados.
"""

from __future__ import annotations

import json
import time
import urllib.request
import urllib.error
from typing import Any, Dict

PROXY_COMPLETIONS_URL = "http://127.0.0.1:10100/v1/chat/completions"

def test_alias(alias: str, test_prompt: str = "Responda em uma frase curta confirmando que você está online.", max_tokens: int = 1024, timeout: int = 100, ensure_proxy: bool = True) -> Dict[str, Any]:
    if ensure_proxy:
        from harness.codex_sync import restart_proxy_service
        ok, message = restart_proxy_service()
        if not ok:
            return {"success": False, "alias": alias, "error": message, "latency": 0}
    payload = {
        "model": alias,
        "messages": [{"role": "user", "content": test_prompt}],
        "max_tokens": max_tokens
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer test-free-fallback"
    }
    
    req = urllib.request.Request(
        PROXY_COMPLETIONS_URL,
        headers=headers,
        data=json.dumps(payload).encode("utf-8")
    )
    
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            dt = time.time() - t0
            choices = data.get("choices", [])
            msg_obj = choices[0].get("message", {}) if choices else {}
            content = msg_obj.get("content") or ""
            if isinstance(content, str):
                content = content.strip()
            else:
                content = str(content)
            if not content:
                raise ValueError("O provedor retornou resposta vazia; inferencia nao confirmada")
            model_info = data.get("model", alias)
            return {
                "success": True,
                "alias": alias,
                "model_resolved": model_info,
                "latency": round(dt, 2),
                "reply": content
            }
    except urllib.error.HTTPError as e:
        dt = time.time() - t0
        raw_err = e.read().decode("utf-8", errors="replace")
        friendly_err = ""
        try:
            err_json = json.loads(raw_err)
            if "error" in err_json:
                err_data = err_json["error"]
                if isinstance(err_data, dict):
                    friendly_err = err_data.get("message", "")
                elif isinstance(err_data, str):
                    friendly_err = err_data
        except Exception:
            pass
        if not friendly_err:
            friendly_err = raw_err[:180]
        return {
            "success": False,
            "alias": alias,
            "latency": round(dt, 2),
            "error": f"HTTP {e.code}: {friendly_err}"
        }
    except Exception as e:
        dt = time.time() - t0
        return {
            "success": False,
            "alias": alias,
            "latency": round(dt, 2),
            "error": str(e)
        }
