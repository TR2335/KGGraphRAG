# ===================================================================
# 文件：mcp_server.py
# 用途：Model Context Protocol (MCP) 2026 标准工具网关（JSON-RPC 2.0 / stdio）
# 所属层级：接口适配层（供 HIS/EMR/企微/飞书/外部 Agent 安全调用中医临床工具）
# 核心功能：
#   - 实现 MCP initialize / ping / tools/list / tools/call 协议
#   - 暴露 6 个经安全消毒的临床确定性工具（严禁暴露裸 Cypher）
# ===================================================================

"""MCP (Model Context Protocol) 临床知识工具网关（JSON-RPC 2.0）。"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any, TextIO

from tcm_kg.agent.tools import AgentTools

MCP_PROTOCOL_VERSION = "2024-11-05"

_MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_tcm_kg",
        "description": "混合检索中医知识图谱（全文 + 向量 + 图邻居 RRF），返回带溯源的证据列表",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索问句或术语"},
                "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_herb",
        "description": "查询中药详情（性味归经毒性功效，有毒/大毒自动隐藏剂量并附就医警示）",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "中药规范名或别名"}},
            "required": ["name"],
        },
    },
    {
        "name": "get_formula",
        "description": "查询方剂详情、组成与主治证候（caution 方剂自动隐藏剂量与用法）",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "方剂规范名或别名"}},
            "required": ["name"],
        },
    },
    {
        "name": "match_patterns",
        "description": (
            "辨证推理：支持口语化症状归一，按 GB/T 16751.2 主症必配加权返回候选证候与鉴别要点"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symptoms": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "症状列表",
                },
                "topk": {"type": "integer", "default": 5, "minimum": 1, "maximum": 20},
            },
            "required": ["symptoms"],
        },
    },
    {
        "name": "check_contraindications",
        "description": "检查一组药材的十八反、十九畏、妊娠禁忌与毒性提示",
        "inputSchema": {
            "type": "object",
            "properties": {
                "herbs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "药材名列表",
                }
            },
            "required": ["herbs"],
        },
    },
    {
        "name": "check_herb_drug_interactions",
        "description": (
            "检查中药与西药联用相互作用（华法林/地高辛/降压药/免疫抑制剂等临床高危风险）"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "herbs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "western_drugs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            },
            "required": ["herbs", "western_drugs"],
        },
    },
    {
        "name": "audit_prescription",
        "description": (
            "五重确定性处方安全核验（L1 毒药 + 十八反十九畏 + 中西药相互作用 + 妊娠 + 毒性）"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "herbs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "处方中药列表",
                },
                "western_drugs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "患者当前并服西药列表（可选）",
                },
                "patient_pregnant": {"type": "boolean", "default": False},
            },
            "required": ["herbs"],
        },
    },
]


class MCPServer:
    """面向企业集成的 MCP 工具服务端（无裸 Cypher 暴露）。"""

    def __init__(self, tools: AgentTools) -> None:
        self._tools = tools
        self._handlers: dict[str, Callable[..., Any]] = {
            "search_tcm_kg": self._tools.hybrid_search,
            "get_herb": self._tools.get_herb,
            "get_formula": self._tools.get_formula,
            "match_patterns": self._tools.match_patterns,
            "check_contraindications": self._tools.check_contraindications,
            "check_herb_drug_interactions": self._tools.check_herb_drug_interactions,
            "audit_prescription": self._tools.audit_prescription,
        }

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any] | None:
        """处理单条 JSON-RPC 2.0 请求；通知类消息返回 None。"""
        req_id = request.get("id")
        method = str(request.get("method") or "")
        params = request.get("params") or {}

        if method == "notifications/initialized":
            return None
        if method == "initialize":
            return self._ok(
                req_id,
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "tcm-kg-mcp", "version": "2.0.0"},
                },
            )
        if method == "ping":
            return self._ok(req_id, {})
        if method == "tools/list":
            return self._ok(req_id, {"tools": _MCP_TOOLS})
        if method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            handler = self._handlers.get(name)
            if handler is None:
                return self._error(req_id, -32601, f"未知工具：{name}")
            if not isinstance(arguments, dict):
                return self._error(req_id, -32602, "arguments 必须是对象")
            try:
                result = handler(**arguments)
                return self._ok(
                    req_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(result, ensure_ascii=False, default=str),
                            }
                        ],
                        "isError": False,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                return self._ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": f"工具执行失败：{exc}"}],
                        "isError": True,
                    },
                )
        return self._error(req_id, -32601, f"不支持的方法：{method}")

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        """按行读取 JSON-RPC 请求并写回响应（stdio 传输）。"""
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for line in in_stream:
            raw = line.strip()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
                response = self.handle_request(payload)
            except json.JSONDecodeError as exc:
                response = self._error(None, -32700, f"JSON 解析错误：{exc}")
            if response is not None:
                out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
                out_stream.flush()

    @staticmethod
    def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


__all__ = ["MCP_PROTOCOL_VERSION", "MCPServer"]
