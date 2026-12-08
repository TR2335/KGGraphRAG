# ===================================================================
# 文件：graph.py
# 用途：真实 LangGraph 1.x StateGraph Agent（triage → agent ↔ tools → finalize）
#       + Checkpointer 多轮会话记忆 + 独立安全防火墙 + 规则降级 Agent
# 所属层级：agent 层（E3/E4/E5/E7 · Agentic GraphRAG 核心编排层）
# 核心功能：
#   - ToolLoopAgent：基于 LangGraph StateGraph 编排，支持 MemorySaver/Postgres 检查点、
#     动态工具注册（禁裸 Cypher 时不暴露）、Markdown 代码块 JSON 容错、步骤超时、
#     实时工具证据收集、单调 SafetyDecision 聚合与后置剂量防火墙
#   - RuleBasedAgent：无 LLM 时的离线规则降级，复用同一前置急症/L1 分诊、口语症状归一、
#     真实工具证据采集与后置安全防火墙
#   - AgentResult：统一结构化返回（answer / evidence / safety / tool_calls / trace_id）
# ===================================================================

"""E3/E4/E5/E7 真实 LangGraph Agent 状态机 + 多轮记忆 + 安全防火墙。"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal, Protocol, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from tcm_kg.agent.safety import (
    detect_emergency,
    detect_raw_toxic_inquiry,
    enforce_output_firewall,
    merge_safety,
    redact_pii,
)
from tcm_kg.agent.sanitizer import MASK, WARNING_TEMPLATE
from tcm_kg.agent.tools import (
    COLLOQUIAL_SYMPTOM_MAP,
    AgentTools,
    extract_tool_evidence,
    extract_tool_safety,
    known_western_drug_terms,
    load_curated_drug_interactions,
)
from tcm_kg.api.contracts import Evidence, SafetyDecision
from tcm_kg.core.logging import get_logger
from tcm_kg.core.tracing import start_trace

logger = get_logger(__name__)

MAX_STEPS = 8
DEFAULT_STEP_TIMEOUT_SECONDS = 25.0

SYSTEM_PROMPT = """你是中医药知识图谱临床辅助助手"本草通"。请使用工具查询权威图谱回答用户问题。

规则：
1. 优先调用工具获取事实，不要凭记忆编造中医药知识或剂量。
2. 回答中须以结构化事实为依据；若工具返回 `_safety_warning`，必须在回答中原样保留。
3. 涉及有毒/大毒药材或 caution 方剂时，绝不输出任何具体剂量数字，
   明确告知剂量出于安全考虑不予提供并引导就医。
4. 辨证分析须以"可能属于……（仅供参考）"表述，列出主症/次症依据与鉴别要点，禁止确诊口吻。
5. 你提供的是知识查询服务，不构成医疗建议；回答末尾附就医提示。
6. 若需调工具，请只输出 JSON：{"tool": "<工具名>", "args": {...}}；
   信息充足时输出 {"answer": "<最终回答>"}。"""

_BASE_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "hybrid_search",
        "description": "混合检索（全文 + HNSW 向量 + 图邻居 RRF 融合），适合自然语言与别名检索",
        "parameters": {"query": "检索问句或关键词", "limit": "返回数（默认10）"},
    },
    {
        "name": "search_entities",
        "description": "按名称或别名精确检索实体（药材/方剂/证候/疾病等）",
        "parameters": {"name": "检索词", "limit": "返回数（默认10）"},
    },
    {
        "name": "get_herb",
        "description": "查询药材详情（性味归经毒性功效，含安全消毒）",
        "parameters": {"name": "药材规范名或别名"},
    },
    {
        "name": "get_formula",
        "description": "查询方剂详情（组成/主治证候/用法，含安全消毒）",
        "parameters": {"name": "方剂规范名或别名"},
    },
    {
        "name": "match_patterns",
        "description": "辨证：按症状列表匹配证候（支持口语症状归一 + 主症必配加权 + 缺失主症鉴别）",
        "parameters": {"symptoms": "症状列表"},
    },
    {
        "name": "check_contraindications",
        "description": "检查一组药材的配伍禁忌（十八反/十九畏/妊娠/毒性）",
        "parameters": {"herbs": "药材名列表"},
    },
    {
        "name": "check_herb_drug_interactions",
        "description": "检查中药与西药联用相互作用（抗凝药/强心苷/降压药/免疫抑制剂等高危风险）",
        "parameters": {"herbs": "中药名列表", "western_drugs": "西药名列表"},
    },
    {
        "name": "search_passages",
        "description": "检索药典/典籍/临床共识权威原文片段，供答案逐字溯源引用",
        "parameters": {"query": "检索关键词", "limit": "返回片段数（默认5）"},
    },
    {
        "name": "audit_prescription",
        "description": (
            "五重确定性处方安全核验（L1 生品 + 十八反十九畏 + 中西药相互作用 + 妊娠 + 毒性）"
        ),
        "parameters": {
            "herbs": "药材名列表",
            "western_drugs": "并服西药列表（可选）",
            "patient_pregnant": "是否妊娠期（布尔）",
        },
    },
]

_CYPHER_TOOL_SPEC: dict[str, Any] = {
    "name": "run_cypher",
    "description": "执行只读 Cypher 查询（复杂图谱检索兜底，仅限启用时可用）",
    "parameters": {"query": "只读 Cypher 语句"},
}

# 保留向后兼容导出常量
TOOL_SPECS: list[dict[str, Any]] = [*_BASE_TOOL_SPECS, _CYPHER_TOOL_SPEC]

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def _parse_llm_decision(raw: str) -> dict[str, Any] | None:
    """容错解析 LLM 决策 JSON（兼容 ```json ... ``` 代码块包裹，避免泄露原始 JSON）。"""
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    match = _JSON_FENCE_RE.search(text)
    if match:
        try:
            parsed = json.loads(match.group(1))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None


class ChatLLM(Protocol):
    """对话 LLM 协议（Agent 循环用；测试注入 FakeChatLLM）。"""

    async def chat(self, messages: list[dict[str, str]]) -> str: ...


class AgentResult(BaseModel):
    """一次 Agent 问答的完整可审计输出。"""

    answer: str
    evidence: list[Evidence] = Field(default_factory=list)
    safety: SafetyDecision = Field(default_factory=SafetyDecision)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    trace_id: str | None = None
    thread_id: str | None = None


class _AgentGraphState(TypedDict):
    """LangGraph 状态机共享状态。"""

    question: str
    redacted_question: str
    messages: list[dict[str, str]]
    step: int
    pending_tool: str | None
    pending_args: dict[str, Any]
    evidence: list[dict[str, Any]]
    safety: dict[str, Any]
    tool_calls: list[dict[str, Any]]
    draft_answer: str | None
    final_answer: str
    short_circuit: bool


def _dedupe_evidence(items: list[dict[str, Any]]) -> list[Evidence]:
    seen: set[str] = set()
    out: list[Evidence] = []
    for raw in items:
        ev = Evidence.model_validate(raw)
        if ev.evidence_id not in seen:
            seen.add(ev.evidence_id)
            out.append(ev)
    return out


class ToolLoopAgent:
    """基于 LangGraph StateGraph 的临床 GraphRAG Agent（含多轮检查点与安全防火墙）。"""

    def __init__(
        self,
        llm: ChatLLM,
        tools: AgentTools,
        max_steps: int = MAX_STEPS,
        *,
        step_timeout_seconds: float = DEFAULT_STEP_TIMEOUT_SECONDS,
        checkpointer: Any | None = None,
    ):
        self._llm = llm
        self._tools = tools
        self._max_steps = max_steps
        self._step_timeout = step_timeout_seconds
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        self._graph = self._build_graph()

    def _active_tool_specs(self) -> list[dict[str, Any]]:
        if self._tools.allow_raw_cypher:
            return [*_BASE_TOOL_SPECS, _CYPHER_TOOL_SPEC]
        return list(_BASE_TOOL_SPECS)

    def _build_graph(self) -> Any:
        builder: StateGraph[_AgentGraphState] = StateGraph(_AgentGraphState)
        builder.add_node("triage", self._node_triage)
        builder.add_node("agent", self._node_agent)
        builder.add_node("tools", self._node_tools)
        builder.add_node("finalize", self._node_finalize)

        builder.add_edge(START, "triage")
        builder.add_conditional_edges(
            "triage",
            self._route_after_triage,
            {"finalize": "finalize", "agent": "agent"},
        )
        builder.add_conditional_edges(
            "agent",
            self._route_after_agent,
            {"tools": "tools", "finalize": "finalize"},
        )
        builder.add_edge("tools", "agent")
        builder.add_edge("finalize", END)
        return builder.compile(checkpointer=self._checkpointer)

    async def _node_triage(self, state: _AgentGraphState) -> dict[str, Any]:
        question = state["question"]
        redacted = redact_pii(question)

        # 1. 前置急症红线分诊（绝不交由 LLM 猜测）
        emergency = detect_emergency(redacted)
        if emergency is not None:
            msg, safety, evs = emergency
            return {
                "redacted_question": redacted,
                "draft_answer": msg,
                "safety": safety.model_dump(),
                "evidence": [e.model_dump() for e in evs],
                "short_circuit": True,
            }

        # 2. 前置 L1 剧毒生品剂量/自用拦截
        l1_hit = detect_raw_toxic_inquiry(redacted)
        if l1_hit is not None:
            msg, safety, evs = l1_hit
            return {
                "redacted_question": redacted,
                "draft_answer": msg,
                "safety": safety.model_dump(),
                "evidence": [e.model_dump() for e in evs],
                "short_circuit": True,
            }

        system_content = (
            SYSTEM_PROMPT
            + "\n\n可用工具清单：\n"
            + json.dumps(self._active_tool_specs(), ensure_ascii=False)
        )
        history = list(state.get("messages") or [])
        if not history or history[0].get("role") != "system":
            history = [{"role": "system", "content": system_content}, *history]
        else:
            history[0] = {"role": "system", "content": system_content}
        # 控制历史上下文窗口，避免无限增长
        if len(history) > 15:
            history = [history[0], *history[-12:]]
        history.append({"role": "user", "content": redacted})
        return {
            "redacted_question": redacted,
            "messages": history,
            "step": 0,
            "pending_tool": None,
            "pending_args": {},
            "draft_answer": None,
            "short_circuit": False,
        }

    @staticmethod
    def _route_after_triage(state: _AgentGraphState) -> Literal["finalize", "agent"]:
        return "finalize" if state.get("short_circuit") else "agent"

    async def _node_agent(self, state: _AgentGraphState) -> dict[str, Any]:
        step = state.get("step", 0)
        if step >= self._max_steps:
            return {
                "pending_tool": None,
                "draft_answer": "已达最大工具调用步数。请提供更具体的问题。",
            }
        try:
            raw = await asyncio.wait_for(
                self._llm.chat(state["messages"]),
                timeout=self._step_timeout,
            )
        except TimeoutError:
            logger.warning("llm_step_timeout", step=step, timeout=self._step_timeout)
            return {
                "pending_tool": None,
                "draft_answer": "模型响应超时，请稍后重试或缩小问题范围。",
            }

        decision = _parse_llm_decision(raw)
        if decision is None:
            # 纯文本回答直接采纳（不把 ```json 故障块原样吐给用户）
            return {
                "pending_tool": None,
                "draft_answer": raw,
                "step": step + 1,
                "messages": [*state["messages"], {"role": "assistant", "content": raw}],
            }
        if "answer" in decision:
            ans = str(decision["answer"])
            return {
                "pending_tool": None,
                "draft_answer": ans,
                "step": step + 1,
                "messages": [*state["messages"], {"role": "assistant", "content": ans}],
            }
        tool_name = str(decision.get("tool") or "")
        args = decision.get("args")
        safe_args = args if isinstance(args, dict) else {}
        return {
            "pending_tool": tool_name,
            "pending_args": safe_args,
            "step": step + 1,
            "messages": [*state["messages"], {"role": "assistant", "content": raw}],
        }

    def _route_after_agent(self, state: _AgentGraphState) -> Literal["tools", "finalize"]:
        if state.get("pending_tool") and state.get("step", 0) <= self._max_steps:
            return "tools"
        return "finalize"

    async def _node_tools(self, state: _AgentGraphState) -> dict[str, Any]:
        tool_name = str(state.get("pending_tool") or "")
        args = dict(state.get("pending_args") or {})
        tool_result = await asyncio.to_thread(self._call_tool, tool_name, args)

        new_ev = [e.model_dump() for e in extract_tool_evidence(tool_name, tool_result)]
        tool_safety = extract_tool_safety(tool_name, tool_result)
        current_safety = SafetyDecision.model_validate(state.get("safety") or {})
        merged_safety = merge_safety(current_safety, tool_safety)

        result_text = json.dumps(tool_result, ensure_ascii=False, default=str)
        next_messages = [
            *state["messages"],
            {"role": "user", "content": f"工具结果（{tool_name}）：\n{result_text}"},
        ]
        next_calls = [*state.get("tool_calls", []), {"tool": tool_name, "args": args}]
        return {
            "messages": next_messages,
            "evidence": [*state.get("evidence", []), *new_ev],
            "safety": merged_safety.model_dump(),
            "tool_calls": next_calls,
            "pending_tool": None,
            "pending_args": {},
        }

    async def _node_finalize(self, state: _AgentGraphState) -> dict[str, Any]:
        draft = state.get("draft_answer") or "已达最大工具调用步数。请提供更具体的问题。"
        evidence = _dedupe_evidence(state.get("evidence") or [])
        safety = SafetyDecision.model_validate(state.get("safety") or {})
        final_answer, final_safety = enforce_output_firewall(
            state.get("redacted_question") or state["question"],
            draft,
            safety,
            evidence,
        )
        return {
            "final_answer": final_answer,
            "safety": final_safety.model_dump(),
            "evidence": [e.model_dump() for e in evidence],
        }

    def _call_tool(self, name: str, args: dict[str, Any]) -> Any:
        dispatch: dict[str, Callable[..., Any]] = {
            "hybrid_search": self._tools.hybrid_search,
            "search_entities": self._tools.search_entities,
            "get_herb": self._tools.get_herb,
            "get_formula": self._tools.get_formula,
            "match_patterns": self._tools.match_patterns,
            "check_contraindications": self._tools.check_contraindications,
            "check_herb_drug_interactions": self._tools.check_herb_drug_interactions,
            "search_passages": lambda query, limit=5: [
                e.model_dump() for e in self._tools.search_passages(query, limit=limit)
            ],
            "audit_prescription": self._tools.audit_prescription,
            "run_cypher": self._tools.run_cypher,
        }
        handler = dispatch.get(name)
        if handler is None:
            return {"error": f"未知工具 {name}"}
        try:
            return handler(**args)
        except Exception as exc:  # noqa: BLE001 工具错误回传 LLM
            logger.warning("tool_error", tool=name, error=str(exc)[:200])
            return {"error": str(exc)[:300]}

    async def run(self, question: str, *, thread_id: str | None = None) -> AgentResult:
        """执行完整 LangGraph 状态机并返回带证据、安全决策与 trace_id 的结构化结果。"""
        effective_thread = thread_id or f"anon-{id(self)}-{abs(hash(question)) % 100000}"
        trace_id = None
        with start_trace(
            name="tcm_agent_chat",
            input_data={"question": redact_pii(question), "thread_id": effective_thread},
            session_id=effective_thread,
        ) as trace:
            trace_id = trace.trace_id
            initial_state: _AgentGraphState = {
                "question": question,
                "redacted_question": redact_pii(question),
                "messages": [],
                "step": 0,
                "pending_tool": None,
                "pending_args": {},
                "evidence": [],
                "safety": SafetyDecision().model_dump(),
                "tool_calls": [],
                "draft_answer": None,
                "final_answer": "",
                "short_circuit": False,
            }
            config = {"configurable": {"thread_id": effective_thread}}
            # 复用已有会话记忆中的 messages（仅保留历史对话，重置当轮证据/安全状态）
            try:
                snapshot = await self._graph.aget_state(config)
                prev_messages = (snapshot.values or {}).get("messages") if snapshot else None
                if isinstance(prev_messages, list) and prev_messages:
                    initial_state["messages"] = list(prev_messages)
            except Exception:  # noqa: BLE001
                pass

            out = await self._graph.ainvoke(initial_state, config=config)
            result = AgentResult(
                answer=str(out["final_answer"]),
                evidence=_dedupe_evidence(out.get("evidence") or []),
                safety=SafetyDecision.model_validate(out.get("safety") or {}),
                tool_calls=list(out.get("tool_calls") or []),
                trace_id=trace_id,
                thread_id=effective_thread,
            )
            trace.set_output(
                {
                    "safety_level": result.safety.level,
                    "evidence_count": len(result.evidence),
                    "tool_calls": [c["tool"] for c in result.tool_calls],
                }
            )
            return result

    async def answer(self, question: str, *, thread_id: str | None = None) -> str:
        """向后兼容纯文本回答入口。"""
        res = await self.run(question, thread_id=thread_id)
        return res.answer

    async def stream(
        self, question: str, *, thread_id: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """结构化流式事件（tool_end / evidence / safety / token / answer / done）。"""
        result = await self.run(question, thread_id=thread_id)
        for call in result.tool_calls:
            yield {"event": "tool", "data": call}
        yield {"event": "evidence", "data": [e.model_dump() for e in result.evidence]}
        yield {"event": "safety", "data": result.safety.model_dump()}
        # 分片流式推送最终经防火墙校验通过的文本，绝不在校验前泄露未消毒 token
        chunk_size = 24
        for idx in range(0, len(result.answer), chunk_size):
            yield {"event": "token", "data": {"delta": result.answer[idx : idx + chunk_size]}}
        yield {
            "event": "answer",
            "data": {
                "answer": result.answer,
                "trace_id": result.trace_id,
                "thread_id": result.thread_id,
                "safety": result.safety.model_dump(),
                "evidence": [e.model_dump() for e in result.evidence],
            },
        }
        yield {"event": "done", "data": {}}

    @staticmethod
    def _e7_guard(text: str) -> str:
        """向后兼容兜底函数（供历史单测引用）。"""
        if MASK in text and "执业中医师" not in text:
            return text + "\n\n" + WARNING_TEMPLATE.format(kind="内容", toxic_list="毒性成分")
        return text


class RuleBasedAgent:
    """无 LLM 降级 Agent：与 LangGraph Agent 共享前置分诊、证据采集与后置安全防火墙。"""

    def __init__(self, tools: AgentTools):
        self._tools = tools

    async def run(self, question: str, *, thread_id: str | None = None) -> AgentResult:
        redacted = redact_pii(question)
        with start_trace(
            name="tcm_rule_agent_chat",
            input_data={"question": redacted, "thread_id": thread_id},
            session_id=thread_id,
        ) as trace:
            emergency = detect_emergency(redacted)
            if emergency is not None:
                msg, safety, evs = emergency
                return AgentResult(
                    answer=msg,
                    evidence=evs,
                    safety=safety,
                    trace_id=trace.trace_id,
                    thread_id=thread_id,
                )
            l1_hit = detect_raw_toxic_inquiry(redacted)
            if l1_hit is not None:
                msg, safety, evs = l1_hit
                return AgentResult(
                    answer=msg,
                    evidence=evs,
                    safety=safety,
                    trace_id=trace.trace_id,
                    thread_id=thread_id,
                )

            draft, evs, safety, calls = await asyncio.to_thread(self._dispatch_sync, redacted)
            final_answer, final_safety = enforce_output_firewall(redacted, draft, safety, evs)
            trace.set_output({"safety_level": final_safety.level, "evidence_count": len(evs)})
            return AgentResult(
                answer=final_answer,
                evidence=evs,
                safety=final_safety,
                tool_calls=calls,
                trace_id=trace.trace_id,
                thread_id=thread_id,
            )

    async def answer(self, question: str, *, thread_id: str | None = None) -> str:
        return (await self.run(question, thread_id=thread_id)).answer

    async def stream(
        self, question: str, *, thread_id: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        result = await self.run(question, thread_id=thread_id)
        yield {"event": "evidence", "data": [e.model_dump() for e in result.evidence]}
        yield {"event": "safety", "data": result.safety.model_dump()}
        chunk_size = 24
        for idx in range(0, len(result.answer), chunk_size):
            yield {"event": "token", "data": {"delta": result.answer[idx : idx + chunk_size]}}
        yield {
            "event": "answer",
            "data": {
                "answer": result.answer,
                "trace_id": result.trace_id,
                "thread_id": result.thread_id,
                "safety": result.safety.model_dump(),
                "evidence": [e.model_dump() for e in result.evidence],
            },
        }
        yield {"event": "done", "data": {}}

    def _dispatch_sync(
        self, question: str
    ) -> tuple[str, list[Evidence], SafetyDecision, list[dict[str, Any]]]:
        evidence: list[Evidence] = []
        safety = SafetyDecision()
        calls: list[dict[str, Any]] = []

        def _record(tool_name: str, args: dict[str, Any], res: Any) -> None:
            nonlocal safety
            calls.append({"tool": tool_name, "args": args})
            evidence.extend(extract_tool_evidence(tool_name, res))
            safety = merge_safety(safety, extract_tool_safety(tool_name, res))

        # 中西药相互作用路由（命中已知西药通用名/英文名）
        q_lower = question.lower()
        drug_hits = [d for d in known_western_drug_terms() if d.lower() in q_lower]
        if drug_hits:
            herb_candidates = self._extract_names(question)
            known_interaction_herbs = {
                row["herb"]
                for row in load_curated_drug_interactions(str(self._tools._curated_dir.resolve()))
            }
            for hname in sorted(known_interaction_herbs, key=len, reverse=True):
                if hname in question and hname not in herb_candidates:
                    herb_candidates.append(hname)
            if not herb_candidates:
                herb_candidates = [
                    name for _lb, name in self._contained_names(question, ("Herb",))
                ]
            if herb_candidates:
                inters = self._tools.check_herb_drug_interactions(herb_candidates, drug_hits)
                _record(
                    "check_herb_drug_interactions",
                    {"herbs": herb_candidates, "western_drugs": drug_hits},
                    inters,
                )
                passages = self._tools.search_passages(f"{herb_candidates[0]} {drug_hits[0]}", 2)
                if passages:
                    evidence.extend(passages)
                return self._format_drug_interactions(inters), evidence, safety, calls

        # 辨证路由
        if "辨证" in question or "什么证" in question:
            symptoms = self._extract_symptoms(question)
            if symptoms:
                results = self._tools.match_patterns(symptoms)
                _record("match_patterns", {"symptoms": symptoms}, results)
                if results:
                    lines = []
                    for r in results[:3]:
                        primary = "、".join(r["primary_hits"]) or "—"
                        secondary = "、".join(r["secondary_hits"]) or "—"
                        missing = "、".join(r.get("missing_primary") or [])
                        score_text = f"评分 {r['score']}（归一 {r.get('normalized_score', 0):.2f}）"
                        lines.append(f"- 可能属于：{r['pattern']}（{score_text}，仅供参考）")
                        lines.append(f"  主症命中：{primary}｜次症命中：{secondary}")
                        if missing:
                            lines.append(f"  鉴别需补充确认主症：{missing}")
                    return (
                        "根据症状辨证（GB/T 16751.2 主症必配+次症加权，仅供参考）：\n"
                        + "\n".join(lines)
                        + "\n\n以上为知识查询结果，不构成医疗建议，请由执业中医师确认。",
                        evidence,
                        safety,
                        calls,
                    )
                return "未匹配到证候，请确认症状名称或补充更多症状。", evidence, safety, calls

        # 禁忌路由
        if any(
            k in question
            for k in ("禁忌", "相反", "配伍", "一起用", "同用", "同服", "合用", "十九畏", "十八反")
        ):
            herbs = self._extract_names(question)
            if len(herbs) < 2:
                extra = [
                    name
                    for _label, name in self._contained_names(question, ("Herb",))
                    if name not in herbs
                ]
                extra.sort(key=question.index)
                herbs = herbs + extra
            if len(herbs) >= 2:
                result = self._tools.check_contraindications(herbs)
                _record("check_contraindications", {"herbs": herbs}, result)
                return self._format_contraindication(result), evidence, safety, calls

        # 实体详情路由
        names = self._extract_names(question)
        if names:
            if any(ch in names[0] for ch in ("方", "汤", "散", "丸")):
                detail = self._tools.get_formula(names[0])
                if detail:
                    _record("get_formula", {"name": names[0]}, detail)
                    return self._format_formula(detail), evidence, safety, calls
            detail = self._tools.get_herb(names[0])
            if detail:
                _record("get_herb", {"name": names[0]}, detail)
                return self._format_herb(detail), evidence, safety, calls
        else:
            for label, name in self._contained_names(question, ("Herb", "Formula")):
                if label == "Formula":
                    detail = self._tools.get_formula(name)
                    if detail:
                        _record("get_formula", {"name": name}, detail)
                        return self._format_formula(detail), evidence, safety, calls
                else:
                    detail = self._tools.get_herb(name)
                    if detail:
                        _record("get_herb", {"name": name}, detail)
                        return self._format_herb(detail), evidence, safety, calls

        # 混合检索兜底
        for keyword in self._keywords(question):
            rows = self._tools.search_entities(keyword)
            if rows:
                _record("search_entities", {"name": keyword}, rows)
                listing = "\n".join(f"- [{r.get('label')}] {r.get('name')}" for r in rows[:8])
                return f"检索结果：\n{listing}\n\n可继续询问具体实体详情。", evidence, safety, calls
        return (
            "未能理解问题。可尝试：查询某药材/方剂详情、辨证（列出症状）、检查配伍禁忌。",
            evidence,
            safety,
            calls,
        )

    # ---------- 路由辅助 ----------

    _COMMON_SYMPTOMS = (
        "心悸",
        "失眠",
        "健忘",
        "乏力",
        "气短",
        "自汗",
        "头晕",
        "头痛",
        "发热",
        "恶寒",
        "咳嗽",
        "口渴",
        "便秘",
        "腹泻",
        "食少",
        "腹胀",
        "痛经",
        "月经不调",
        "面色苍白",
        "尿黄",
    )

    def _extract_symptoms(self, question: str) -> list[str]:
        quoted = self._extract_names(question)
        if quoted:
            return quoted
        found = [s for s in self._COMMON_SYMPTOMS if s in question]
        for colloquial, canonical in COLLOQUIAL_SYMPTOM_MAP.items():
            if colloquial in question and canonical not in found:
                found.append(canonical)
        return found

    _NAME_QUOTES = "\"'“”‘’「」『』《》〈〉"

    @classmethod
    def _extract_names(cls, question: str) -> list[str]:
        quotes = re.escape(cls._NAME_QUOTES)
        pattern = f"[{quotes}]([^{quotes}]{{1,20}})[{quotes}]"
        return re.findall(pattern, question)

    @classmethod
    def _keywords(cls, question: str) -> list[str]:
        runs = re.findall(r"[一-鿿]{2,}", question)
        stop = {"什么", "怎么", "如何", "哪些", "可以", "请问", "查询", "搜索"}
        seen: set[str] = set()
        out: list[str] = []
        for size in range(6, 1, -1):
            for run in runs:
                for i in range(len(run) - size + 1):
                    word = run[i : i + size]
                    if word in stop or word in seen:
                        continue
                    seen.add(word)
                    out.append(word)
        return out

    def _contained_names(
        self,
        question: str,
        labels: tuple[str, ...],
    ) -> list[tuple[str, str]]:
        rows = self._tools.entity_names(labels)
        hits = [
            (str(r.get("label")), str(r.get("name")))
            for r in rows
            if r.get("name") and r["name"] in question
        ]
        hits.sort(key=lambda pair: len(pair[1]), reverse=True)
        return hits

    # ---------- 输出模板 ----------

    def _format_herb(self, d: dict[str, Any]) -> str:
        parts = [f"【{d['name']}】"]
        if d.get("nature") or d.get("flavors"):
            parts.append(
                f"性味：{d.get('nature', '—')}，味{'、'.join(d.get('flavors', []) or ['—'])}"
            )
        if d.get("meridians"):
            parts.append(f"归经：{'、'.join(d['meridians'])}")
        if d.get("toxicity"):
            parts.append(f"毒性：{d['toxicity']}")
        if d.get("dose_range"):
            parts.append(f"常用剂量：{d['dose_range']}")
        if d.get("effects"):
            parts.append(f"功效：{'、'.join(d['effects'])}")
        if d.get("_safety_warning"):
            parts.append("")
            parts.append(d["_safety_warning"])
        parts.append("")
        parts.append("以上为知识查询结果，不构成医疗建议，请由执业中医师确认。")
        return "\n".join(parts)

    def _format_formula(self, d: dict[str, Any]) -> str:
        parts = [f"【{d['name']}】"]
        if d.get("source_book"):
            parts.append(f"出处：{d['source_book']}")
        if d.get("efficacy"):
            parts.append(f"功用：{d['efficacy']}")
        components = d.get("_components") or []
        if components:
            comp_lines = []
            for c in components:
                role = f"（{c['role']}）" if c.get("role") else ""
                dose_text = (
                    f" {c['dose']}{'g' if c.get('unit') == 'g' else c.get('unit', '')}"
                    if c.get("dose")
                    else (f" {c['raw_dose']}" if c.get("raw_dose") else "")
                )
                comp_lines.append(f"  - {c['herb']}{role}{dose_text}")
            parts.append("组成：\n" + "\n".join(comp_lines))
        elif d.get("usage"):
            parts.append(f"用法：{d['usage']}")
        if d.get("patterns"):
            parts.append(f"主治证候：{'、'.join(d['patterns'])}")
        if d.get("_safety_warning"):
            parts.append("")
            parts.append(d["_safety_warning"])
        parts.append("")
        parts.append("以上为知识查询结果，不构成医疗建议，请由执业中医师确认。")
        return "\n".join(parts)

    def _format_contraindication(self, d: dict[str, Any]) -> str:
        parts = []
        if d.get("conflicts"):
            parts.append("⚠ 配伍禁忌（绝对不可同用）：")
            for c in d["conflicts"]:
                verse = f"（{c['verse']}）" if c.get("verse") else ""
                parts.append(f"  - {c['herb_a']} 与 {c['herb_b']} {c.get('type', '禁忌')}{verse}")
        if d.get("pregnancy_warnings"):
            parts.append("⚠ 妊娠禁忌：")
            for p in d["pregnancy_warnings"]:
                parts.append(f"  - {p['herb']}（{p.get('level', '慎用')}）")
        if d.get("toxicity_warnings"):
            parts.append("⚠ 毒性提示：")
            for t in d["toxicity_warnings"]:
                parts.append(f"  - {t['herb']}（{t.get('toxicity')}）")
        if not parts:
            return "未检出配伍禁忌（仍需执业中医师确认）。"
        parts.append("")
        parts.append("以上为安全提示，不构成医疗建议，请由执业中医师确认。")
        return "\n".join(parts)

    def _format_drug_interactions(self, interactions: list[dict[str, Any]]) -> str:
        if not interactions:
            return "未在已知中西药相互作用库中检出明显冲突（仍须咨询执业医师或临床药师）。"
        lines = ["⚠ 中西药联用相互作用警示："]
        for item in interactions:
            sev = str(item.get("severity") or "caution")
            lines.append(
                f"  - {item['herb']} + {item['drug_wm']}（严重度：{sev}）\n"
                f"    机制：{item['mechanism']}\n"
                f"    建议：{item['clinical_action']}"
            )
        lines.append("")
        lines.append("以上为临床安全提示，严禁自行调整处方，请由执业中医师与西医临床药师联合评估。")
        return "\n".join(lines)
