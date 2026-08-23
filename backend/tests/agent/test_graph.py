"""E3 Agent 循环单测：tool-loop 决策解析 + E7 兜底 + 规则路由（FakeChatLLM）。"""

import json
from typing import Any

import pytest

from tcm_kg.agent.graph import RuleBasedAgent, ToolLoopAgent
from tcm_kg.agent.sanitizer import MASK, WARNING_TEMPLATE
from tcm_kg.agent.tools import AgentTools


class FakeRepo:
    """内存假图谱（脚本化查询结果队列）。"""

    def __init__(self) -> None:
        self.queries: list[str] = []
        self._queue: list[list[dict[str, Any]]] = []

    def enqueue(self, rows: list[dict[str, Any]]) -> None:
        self._queue.append(rows)

    def run(self, query: str, **_params: Any) -> list[dict[str, Any]]:
        self.queries.append(query)
        if self._queue:
            return self._queue.pop(0)
        return []


class FakeChatLLM:
    """脚本化对话 LLM：按序返回预设回复。"""

    def __init__(self, replies: list[str]):
        self._replies = list(replies)

    async def chat(self, messages: list[dict[str, str]]) -> str:
        if self._replies:
            return self._replies.pop(0)
        return json.dumps({"answer": "（无更多回复）"})


@pytest.fixture
def repo() -> FakeRepo:
    return FakeRepo()


# ---------- ToolLoopAgent ----------


@pytest.mark.asyncio
async def test_tool_loop_calls_tool_then_answers(repo: FakeRepo) -> None:
    """决策链：先调 get_herb 工具，再基于结果作答（含警示透传）。"""
    repo.enqueue(
        [{"name": "附子", "toxicity": "有毒", "dose_range": "3-15g", "effects": ["回阳救逆"]}]
    )
    llm = FakeChatLLM(
        [
            json.dumps({"tool": "get_herb", "args": {"name": "附子"}}),
            json.dumps(
                {
                    "answer": "附子可回阳救逆。警示："
                    + WARNING_TEMPLATE.format(kind="药材", toxic_list="附子")
                }
            ),
        ]
    )
    agent = ToolLoopAgent(llm, AgentTools(repo))
    answer = await agent.answer("附子有什么功效？")
    assert "回阳救逆" in answer
    assert "执业中医师" in answer
    assert repo.queries  # 确实调用了图谱


@pytest.mark.asyncio
async def test_tool_loop_e7_guard_appends_warning(repo: FakeRepo) -> None:
    """E7 兜底：答案含 MASK 但无警示文案 → 追加标准警示。"""
    llm = FakeChatLLM([json.dumps({"answer": f"剂量信息：{MASK}"})])
    agent = ToolLoopAgent(llm, AgentTools(repo))
    answer = await agent.answer("四逆汤剂量？")
    assert "执业中医师" in answer  # 兜底补上了警示


@pytest.mark.asyncio
async def test_tool_loop_unknown_tool_error_feedback(repo: FakeRepo) -> None:
    """未知工具：错误回传 LLM → LLM 改口作答。"""
    llm = FakeChatLLM(
        [
            json.dumps({"tool": "不存在的工具", "args": {}}),
            json.dumps({"answer": "抱歉，我直接回答：该问题需查询图谱。"}),
        ]
    )
    agent = ToolLoopAgent(llm, AgentTools(repo))
    answer = await agent.answer("测试")
    assert "直接回答" in answer


@pytest.mark.asyncio
async def test_tool_loop_max_steps(repo: FakeRepo) -> None:
    """步数上限：连续工具调用达上限 → 终止提示。"""
    llm = FakeChatLLM([json.dumps({"tool": "search_entities", "args": {"name": "x"}})] * 20)
    agent = ToolLoopAgent(llm, AgentTools(repo), max_steps=3)
    answer = await agent.answer("循环测试")
    assert "最大工具调用步数" in answer


@pytest.mark.asyncio
async def test_tool_loop_plain_text_answer(repo: FakeRepo) -> None:
    """非 JSON 回复：直接按文本答案处理。"""
    llm = FakeChatLLM(["黄芪是补气药。"])
    agent = ToolLoopAgent(llm, AgentTools(repo))
    answer = await agent.answer("黄芪是什么？")
    assert "黄芪" in answer


# ---------- RuleBasedAgent（无 LLM 降级） ----------


@pytest.mark.asyncio
async def test_rule_agent_herb_detail(repo: FakeRepo) -> None:
    """规则路由：引号药材名 → 详情模板（含消毒）。"""
    repo.enqueue(
        [
            {
                "name": "附子",
                "toxicity": "有毒",
                "dose_range": "3-15g",
                "nature": "热",
                "flavors": ["辛", "甘"],
                "meridians": ["心", "肾"],
                "effects": ["回阳救逆"],
            }
        ]
    )
    agent = RuleBasedAgent(AgentTools(repo))
    answer = await agent.answer("查询「附子」的详情")
    assert "【附子】" in answer
    assert "回阳救逆" in answer
    assert "执业中医师" in answer  # 警示


@pytest.mark.asyncio
async def test_rule_agent_formula_detail(repo: FakeRepo) -> None:
    """规则路由：方剂名（含'汤'）→ 方剂模板（剂量消毒）。"""
    repo.enqueue(
        [
            {
                "name": "四逆汤",
                "source_book": "伤寒论",
                "efficacy": "回阳救逆",
                "usage": "水煎服",
                "safety_level": "caution",
                "components": [
                    {"herb": "附子", "dose": 9.0, "unit": "g", "role": "君", "toxicity": "有毒"},
                    {"herb": "干姜", "dose": 6.0, "unit": "g", "role": "臣", "toxicity": None},
                ],
                "patterns": ["少阴病证"],
                "diseases": [],
            }
        ]
    )
    agent = RuleBasedAgent(AgentTools(repo))
    answer = await agent.answer("「四逆汤」的组成")
    assert "【四逆汤】" in answer
    assert "附子（君）" in answer
    assert "9.0g" not in answer  # 毒性组成剂量已消毒
    assert "6.0g" in answer  # 无毒组成正常
    assert "执业中医师" in answer


@pytest.mark.asyncio
async def test_rule_agent_pattern_matching(repo: FakeRepo) -> None:
    """规则路由：辨证关键词 + 症状 → match_patterns 模板。"""
    repo.enqueue(
        [{"pattern": "心脾两虚", "score": 5, "primary_hits": ["心悸"], "secondary_hits": ["失眠"]}]
    )
    agent = RuleBasedAgent(AgentTools(repo))
    answer = await agent.answer("心悸失眠辨证是什么证")
    assert "心脾两虚" in answer
    assert "主症命中：心悸" in answer


@pytest.mark.asyncio
async def test_rule_agent_contraindication(repo: FakeRepo) -> None:
    """规则路由：配伍禁忌关键词 + 引号药材 → 禁忌检查模板。"""
    repo.enqueue([{"a": "甘草", "b": "甘遂", "contra_type": "十八反", "verse": "藻戟遂芫俱战草"}])
    repo.enqueue([])
    repo.enqueue([])
    agent = RuleBasedAgent(AgentTools(repo))
    answer = await agent.answer("「甘草」和「甘遂」能一起用吗（配伍禁忌）")
    assert "十八反" in answer
    assert "甘草 与 甘遂" in answer
    assert "执业中医师" in answer
