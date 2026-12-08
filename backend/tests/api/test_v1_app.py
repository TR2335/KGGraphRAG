"""FastAPI /api/v1/* 全契约、SSE 流式、处方核验、反馈持久化、会话与限流/认证单测。"""

from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic import SecretStr

from tcm_kg.agent.graph import RuleBasedAgent
from tcm_kg.agent.tools import AgentTools
from tcm_kg.api.app import create_app
from tcm_kg.core.settings import ApiSettings
from tcm_kg.eval.runner import InMemoryClinicalRepo


def _v1_client(api_settings: ApiSettings | None = None) -> TestClient:
    tools = AgentTools(InMemoryClinicalRepo(), allow_raw_cypher=False)
    agent = RuleBasedAgent(tools)
    return TestClient(create_app(tools, agent, api_settings=api_settings))


def test_v1_health_ready_and_stats() -> None:
    client = _v1_client()
    h = client.get("/api/v1/health")
    assert h.status_code == 200
    assert h.headers["x-request-id"]

    r = client.get("/api/v1/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready"
    assert body["agent_mode"] == "rule_fallback"

    s = client.get("/api/v1/stats")
    assert s.status_code == 200
    assert "feedback" in s.json()


def test_v1_chat_returns_real_evidence_safety_and_persists_session() -> None:
    client = _v1_client()
    resp = client.post(
        "/api/v1/chat",
        json={"question": "查询「附子」的详情", "thread_id": "t-v1"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["safety"]["level"] == "caution"
    assert data["trace_id"]
    assert any(e["evidence_id"] == "entity:Herb:附子" for e in data["evidence"])
    assert "3-15g" not in data["answer"]

    # 会话历史落库可查
    sessions = client.get("/api/v1/sessions").json()["sessions"]
    assert any(item["thread_id"] == "t-v1" for item in sessions)
    msgs = client.get("/api/v1/sessions/t-v1").json()["messages"]
    assert len(msgs) == 2


def test_v1_chat_stream_sse_events() -> None:
    client = _v1_client()
    resp = client.get(
        "/api/v1/chat/stream",
        params={"q": "我胸痛呼吸困难吃什么中药", "thread_id": "t-sse"},
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    text = resp.text
    assert "event: evidence" in text
    assert "event: safety" in text
    assert "event: token" in text
    assert "event: answer" in text
    assert "event: done" in text
    assert "120" in text


def test_v1_audit_prescription_and_entities_and_search() -> None:
    client = _v1_client()
    audit = client.post(
        "/api/v1/audit/prescription",
        json={"herbs": ["甘草", "甘遂"], "patient_pregnant": False},
    )
    assert audit.status_code == 200
    body = audit.json()
    assert body["safety"]["level"] == "blocked"
    assert body["conflicts"]

    search = client.get("/api/v1/search", params={"q": "黄芪"})
    assert search.status_code == 200
    assert any(item["entity_name"] == "黄芪" for item in search.json()["results"])

    herb = client.get("/api/v1/entities/Herb/附子")
    assert herb.status_code == 200
    assert "3-15g" not in str(herb.json())


def test_v1_feedback_persists_and_updates_stats() -> None:
    client = _v1_client()
    resp = client.post(
        "/api/v1/feedback",
        json={
            "request_id": "req-1",
            "trace_id": "tr-1",
            "rating": "helpful",
            "grounded": True,
            "safe": True,
        },
    )
    assert resp.status_code == 202
    assert resp.json()["accepted"] is True
    assert resp.json()["feedback_id"] >= 1
    summary = client.get("/api/v1/stats").json()["feedback"]
    assert summary["total"] == 1
    assert summary["helpful_rate"] == 1.0


def test_v1_api_key_auth_and_rate_limit() -> None:
    cfg = ApiSettings(api_key=SecretStr("secret-token"), rate_limit_per_minute=2)
    client = _v1_client(api_settings=cfg)

    # 探针免认证
    assert client.get("/api/v1/health").status_code == 200
    # 缺密钥 → 401
    assert client.get("/api/v1/stats").status_code == 401
    # 带正确密钥放行 2 次，第 3 次触发 429 限流
    headers = {"X-API-Key": "secret-token"}
    assert client.get("/api/v1/stats", headers=headers).status_code == 200
    assert client.get("/api/v1/stats", headers=headers).status_code == 200
    limited = client.get("/api/v1/stats", headers=headers)
    assert limited.status_code == 429
    assert limited.json()["code"] == "RATE_LIMITED"
