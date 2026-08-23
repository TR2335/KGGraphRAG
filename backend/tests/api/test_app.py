"""F API 单测：端点 + F3 双点掩码（TestClient + Fake 全注入）。"""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tcm_kg.agent.graph import RuleBasedAgent, ToolLoopAgent
from tcm_kg.agent.tools import AgentTools
from tcm_kg.api.app import create_app


class FakeRepo:
    def __init__(self) -> None:
        self._queue: list[list[dict[str, Any]]] = []

    def enqueue(self, rows: list[dict[str, Any]]) -> None:
        self._queue.append(rows)

    def run(self, query: str, **_params: Any) -> list[dict[str, Any]]:
        if self._queue:
            return self._queue.pop(0)
        return []


class FakeChatLLM:
    def __init__(self, replies: list[str]):
        self._replies = list(replies)

    async def chat(self, _messages: list[dict[str, str]]) -> str:
        if self._replies:
            return self._replies.pop(0)
        return '{"answer": "默认回复"}'


@pytest.fixture
def repo() -> FakeRepo:
    return FakeRepo()


def _client(repo: FakeRepo, llm: FakeChatLLM | None = None) -> TestClient:
    tools = AgentTools(repo)
    agent = ToolLoopAgent(llm, tools) if llm else RuleBasedAgent(tools)
    return TestClient(create_app(tools, agent))


def test_health(repo: FakeRepo) -> None:
    client = _client(repo)
    assert client.get("/api/health").json() == {"status": "ok"}


def test_chat_rule_agent(repo: FakeRepo) -> None:
    """问答端点：规则 Agent 模板回答（含警示）。"""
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
    client = _client(repo)
    resp = client.post("/api/chat", json={"question": "查询「附子」详情"})
    assert resp.status_code == 200
    body = resp.json()
    assert "【附子】" in body["answer"]
    assert "执业中医师" in body["answer"]
    assert "3-15g" not in body["answer"]  # 剂量已消毒


def test_herb_endpoint_double_mask(repo: FakeRepo) -> None:
    """F3 双点掩码：API 出口再次消毒（工具层已消毒的也复核）。"""
    repo.enqueue([{"name": "附子", "toxicity": "有毒", "dose_range": "3-15g", "effects": []}])
    client = _client(repo)
    resp = client.get("/api/herb/附子")
    assert resp.status_code == 200
    body = resp.json()
    assert "3-15g" not in str(body)
    assert body["dose_range"].startswith("【剂量信息已隐藏")
    assert "执业中医师" in body["_safety_warning"]


def test_herb_404(repo: FakeRepo) -> None:
    client = _client(repo)
    assert client.get("/api/herb/不存在").status_code == 404


def test_formula_endpoint_mask(repo: FakeRepo) -> None:
    """方剂端点：caution 剂量消毒。"""
    repo.enqueue(
        [
            {
                "name": "四逆汤",
                "usage": "水煎服",
                "safety_level": "caution",
                "components": [
                    {"herb": "附子", "dose": 9.0, "unit": "g", "role": "君", "toxicity": "有毒"}
                ],
                "patterns": [],
                "diseases": [],
            }
        ]
    )
    client = _client(repo)
    resp = client.get("/api/formula/四逆汤")
    body = resp.json()
    assert body["usage"].startswith("【剂量信息已隐藏")
    assert "9.0" not in str(body.get("_components", []))


def test_graph_endpoint(repo: FakeRepo) -> None:
    """图谱可视化数据：节点 + 边过滤。"""
    repo.enqueue([{"label": "Herb", "name": "黄芪"}])
    repo.enqueue([{"source": "黄芪", "relation": "HAS_EFFECT", "target": "补气"}])
    client = _client(repo)
    resp = client.get("/api/graph")
    body = resp.json()
    assert body["nodes"] == [{"label": "Herb", "name": "黄芪"}]
    # target 不在节点集 → 边被过滤
    assert body["edges"] == []


def test_chat_llm_agent(repo: FakeRepo) -> None:
    """LLM Agent 注入：tool-loop 走通。"""
    import json

    repo.enqueue([{"name": "黄芪", "toxicity": "无毒", "dose_range": "9-30g", "effects": ["补气"]}])
    llm = FakeChatLLM(
        [
            json.dumps({"tool": "get_herb", "args": {"name": "黄芪"}}),
            json.dumps({"answer": "黄芪补气，常用 9-30g。不构成医疗建议。"}),
        ]
    )
    client = _client(repo, llm)
    resp = client.post("/api/chat", json={"question": "黄芪功效？"})
    assert "补气" in resp.json()["answer"]
