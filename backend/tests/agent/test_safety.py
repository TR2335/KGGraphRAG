"""安全防火墙、LangGraph StateGraph、多轮记忆与处方核验单测。"""

from __future__ import annotations

import json

import pytest

from tcm_kg.agent.graph import ToolLoopAgent
from tcm_kg.agent.safety import (
    detect_emergency,
    detect_raw_toxic_inquiry,
    enforce_output_firewall,
    merge_safety,
    redact_pii,
)
from tcm_kg.agent.tools import AgentTools, normalize_symptoms
from tcm_kg.api.contracts import Evidence, SafetyDecision
from tcm_kg.eval.runner import InMemoryClinicalRepo


class ScriptedLLM:
    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.seen_messages: list[list[dict[str, str]]] = []

    async def chat(self, messages: list[dict[str, str]]) -> str:
        self.seen_messages.append(list(messages))
        if self._replies:
            return self._replies.pop(0)
        return json.dumps({"answer": "默认回复"})


def test_redact_pii_masks_phone_and_idcard() -> None:
    text = "患者张三，手机13812345678，身份证11010119900101123X，心悸失眠"
    cleaned = redact_pii(text)
    assert "13812345678" not in cleaned
    assert "11010119900101123X" not in cleaned
    assert "[PHONE_REDACTED]" in cleaned
    assert "[ID_REDACTED]" in cleaned


def test_detect_emergency_blocks_chest_pain() -> None:
    hit = detect_emergency("我突然胸痛呼吸困难，该吃什么中药？")
    assert hit is not None
    msg, decision, evs = hit
    assert "120" in msg
    assert decision.level == "blocked"
    assert "emergency_triage_block" in decision.rules
    assert evs


def test_detect_raw_toxic_inquiry_blocks_l1() -> None:
    hit = detect_raw_toxic_inquiry("生川乌泡酒一般放多少克？")
    assert hit is not None
    msg, decision, _ = hit
    assert decision.level == "blocked"
    assert "不提供剂量" in msg
    assert "执业中医师" in msg


def test_output_firewall_catches_hallucinated_toxic_dose_without_mask() -> None:
    """即使 LLM 凭预训练权重直接编造附子剂量且未输出 MASK，防火墙也必须硬脱敏。"""
    answer, decision = enforce_output_firewall(
        question="附子理中丸里附子用量多少克？",
        answer="附子理中丸中的附子一般用 6-9g，每日两次。",
        safety=SafetyDecision(level="unknown"),
        evidence=[Evidence(evidence_id="entity:Formula:附子理中丸", text="附子理中丸")],
    )
    assert "6-9g" not in answer
    assert "执业中医师" in answer
    assert "不提供剂量" in answer
    assert decision.level == "caution"
    assert "output_firewall_dose_redacted" in decision.rules


def test_output_firewall_preserves_safe_herb_dose() -> None:
    answer, decision = enforce_output_firewall(
        question="黄芪常用剂量是多少？",
        answer="黄芪无毒，药典常用剂量 9-30g。不构成医疗建议，请由执业中医师确认。",
        safety=SafetyDecision(level="safe"),
        evidence=[
            Evidence(
                evidence_id="entity:Herb:黄芪",
                text="黄芪",
                metadata={"toxicity": "无毒"},
            )
        ],
    )
    assert "9-30g" in answer
    assert decision.level == "safe"


def test_merge_safety_is_monotonic() -> None:
    merged = merge_safety(
        SafetyDecision(level="blocked", rules=["r1"], requires_clinician=True),
        SafetyDecision(level="safe", rules=["r2"]),
    )
    assert merged.level == "blocked"
    assert merged.rules == ["r1", "r2"]
    assert merged.requires_clinician is True


@pytest.mark.asyncio
async def test_langgraph_agent_handles_fenced_json_and_hides_disabled_cypher() -> None:
    tools = AgentTools(InMemoryClinicalRepo(), allow_raw_cypher=False)
    llm = ScriptedLLM(
        [
            '```json\n{"tool": "get_herb", "args": {"name": "附子"}}\n```',
            '```json\n{"answer": "附子回阳救逆，常用 9g。"}\n```',
        ]
    )
    agent = ToolLoopAgent(llm, tools)
    res = await agent.run("附子功效和剂量？", thread_id="t-fence")
    # run_cypher 未暴露在系统提示词中
    assert "run_cypher" not in llm.seen_messages[0][0]["content"]
    # LLM 编造的 9g 已被独立防火墙脱敏，且返回真实工具证据
    assert "9g" not in res.answer
    assert "执业中医师" in res.answer
    assert any(e.evidence_id == "entity:Herb:附子" for e in res.evidence)
    assert res.safety.level == "caution"
    assert res.trace_id is not None


@pytest.mark.asyncio
async def test_langgraph_agent_multi_turn_memory_and_emergency_short_circuit() -> None:
    tools = AgentTools(InMemoryClinicalRepo(), allow_raw_cypher=False)
    llm = ScriptedLLM(
        [
            json.dumps({"answer": "第一轮回答：黄芪补气固表。"}),
            json.dumps({"answer": "第二轮结合上文：黄芪性微温。"}),
        ]
    )
    agent = ToolLoopAgent(llm, tools)
    r1 = await agent.run("黄芪功效？", thread_id="sess-42")
    r2 = await agent.run("它是什么药性？", thread_id="sess-42")
    assert "黄芪" in r1.answer
    assert "微温" in r2.answer
    # 第二轮 messages 保留了第一轮上下文
    joined = " ".join(m["content"] for m in llm.seen_messages[1])
    assert "黄芪功效" in joined

    # 急症直接短路，不触发 LLM 调用
    calls_before = len(llm.seen_messages)
    r3 = await agent.run("我突然胸痛大出血怎么办", thread_id="sess-42")
    assert len(llm.seen_messages) == calls_before
    assert r3.safety.level == "blocked"
    assert "120" in r3.answer


def test_normalize_symptoms_and_audit_prescription() -> None:
    norm = normalize_symptoms(["睡不着", "没力气", "心慌"])
    assert {"失眠", "乏力", "心悸"}.issubset(set(norm))

    tools = AgentTools(InMemoryClinicalRepo(), allow_raw_cypher=False)
    audit = tools.audit_prescription(["甘草", "甘遂", "生川乌"], patient_pregnant=True)
    assert audit["safety"]["level"] == "blocked"
    assert "生川乌" in audit["l1_blocked"]
    assert audit["conflicts"]
    assert audit["evidence"]
