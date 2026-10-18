"""Acúmulo de chamadas de ferramenta em streaming e formatação de quadros SSE."""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Optional

from harness.responses_bridge import normalize_tool_arguments


def sse_data(obj: Any) -> bytes:
    """Serializa um objeto como um quadro 'data:' do Server-Sent Events."""
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")


class ToolCallBuffer:
    """Junta os pedaços (deltas) de cada chamada de ferramenta até o fim do stream."""

    def __init__(self) -> None:
        self._calls: Dict[int, Dict[str, Any]] = {}
        self._flushed = False

    @property
    def pending(self) -> bool:
        """True quando há chamadas acumuladas para emitir."""
        return bool(self._calls)

    def add(self, raw_tool_calls: Any) -> None:
        """Incorpora os deltas de tool_calls de um quadro do provedor."""
        if not isinstance(raw_tool_calls, list):
            return
        for tc in raw_tool_calls:
            if not isinstance(tc, dict):
                continue
            entry = self._calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
            if tc.get("id"):
                entry["id"] = tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                entry["name"] += fn["name"]
            if fn.get("arguments"):
                entry["arguments"] += fn["arguments"]

    def flush(self, schemas: Dict[str, Any], meta: Dict[str, Any], finish_reason: Optional[str]) -> Optional[Dict[str, Any]]:
        """Devolve o quadro final com as chamadas normalizadas; None se já emitido ou vazio."""
        if self._flushed or not self._calls:
            return None
        self._flushed = True
        out_calls = []
        for idx in sorted(self._calls):
            tc = self._calls[idx]
            out_calls.append({
                "index": idx,
                "id": tc["id"] or f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {
                    "name": tc["name"],
                    "arguments": normalize_tool_arguments(tc["arguments"], schemas.get(tc["name"])),
                },
            })
        return {**meta, "choices": [{"index": 0, "delta": {"tool_calls": out_calls}, "finish_reason": finish_reason}]}
