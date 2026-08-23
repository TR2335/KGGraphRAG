"""F FastAPI 最小服务（垂直切片）：问答 + 实体查询 + 图谱可视化数据。

F3 序列化掩码（ADR-013）：所有出口再过一次 sanitize（双点掩码的 API 侧），
即使工具层遗漏也不泄露剂量。
"""

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from tcm_kg.agent.graph import RuleBasedAgent, ToolLoopAgent
from tcm_kg.agent.sanitizer import sanitize_formula, sanitize_herb
from tcm_kg.agent.tools import AgentTools
from tcm_kg.core.logging import get_logger, setup_logging

logger = get_logger(__name__)


class ChatRequest(BaseModel):
    """问答请求。"""

    question: str = Field(min_length=1, max_length=2000)


class ChatResponse(BaseModel):
    """问答响应（含安全警示透传）。"""

    answer: str
    safety_warning: str | None = None


def create_app(
    tools: AgentTools,
    agent: ToolLoopAgent | RuleBasedAgent | None = None,
) -> FastAPI:
    """应用工厂（tools/agent 注入；测试用 Fake）。"""
    app = FastAPI(title="本草通 2.0 API", version="0.1.0")
    setup_logging(dev=True)
    if agent is None:
        agent = RuleBasedAgent(tools)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest) -> ChatResponse:
        answer = await agent.answer(req.question)
        warning = None
        if "执业中医师" in answer and "不提供剂量" in answer:
            warning = "毒性内容警示已随答案给出"
        return ChatResponse(answer=answer, safety_warning=warning)

    @app.get("/api/herb/{name}")
    async def herb_detail(name: str) -> dict[str, Any]:
        """药材详情（F3：出口再消毒）。"""
        detail = tools.get_herb(name)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"药材不存在：{name}")
        return sanitize_herb(detail)  # 双点掩码（工具层 + API 层）

    @app.get("/api/formula/{name}")
    async def formula_detail(name: str) -> dict[str, Any]:
        """方剂详情（F3：出口再消毒）。"""
        detail = tools.get_formula(name)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"方剂不存在：{name}")
        return sanitize_formula(detail, detail.get("_components") or [])

    @app.get("/api/graph")
    async def graph(limit: int = 120) -> dict[str, Any]:
        """图谱可视化数据（节点 + 边，限量）。"""
        nodes = tools.run_cypher(
            f"MATCH (n) RETURN labels(n)[0] AS label, n.name AS name LIMIT {limit}"
        )
        edges = tools.run_cypher(
            "MATCH (a)-[r]->(b) RETURN a.name AS source, type(r) AS relation, "
            f"b.name AS target LIMIT {limit * 2}"
        )
        names = {n["name"] for n in nodes}
        edges = [e for e in edges if e["source"] in names and e["target"] in names]
        return {"nodes": nodes, "edges": edges}

    return app


def create_default_app() -> FastAPI:
    """生产工厂：Neo4j repo + LLM（可用时）/规则 Agent。"""
    from tcm_kg.agent.graph import RuleBasedAgent, ToolLoopAgent
    from tcm_kg.graphdb.repo import build_repo_from_settings
    from tcm_kg.pipeline.llm import build_llm_from_settings

    repo = build_repo_from_settings()
    tools = AgentTools(repo)
    try:
        llm = build_llm_from_settings()
        agent: ToolLoopAgent | RuleBasedAgent = ToolLoopAgent(llm, tools)
    except Exception as exc:  # noqa: BLE001 LLM 未配置 → 规则 Agent
        logger.warning("llm_unavailable_fallback_rule_agent", error=str(exc)[:200])
        agent = RuleBasedAgent(tools)
    return create_app(tools, agent)
