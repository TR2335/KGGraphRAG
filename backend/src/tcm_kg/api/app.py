# ===================================================================
# 文件：app.py
# 用途：生产加固版 FastAPI 服务（v1 契约 + SSE 流式 + 双点安全掩码 + 限流/认证/审计）
# 所属层级：api 层（Phase F · 在线服务出口）
# 核心功能：
#   - 接入 ApiSettings（CORS/环境日志/限流/超时/可选 API Key 认证）与 lifespan 资源释放
#   - /api/v1/chat 与 /api/v1/chat/stream 直接消费 AgentResult（真实证据/安全决策/trace_id）
#   - /api/v1/audit/prescription 确定性处方安全核验
#   - /api/v1/feedback 持久化 SQLite 并关联 Langfuse 评分；/api/v1/sessions 会话历史
#   - 同步图谱查询统一通过 asyncio.to_thread 执行，不阻塞事件循环
#   - F3 双点掩码：实体接口出口二次 sanitize，保留 /api/* 旧端点兼容
# ===================================================================

"""Phase F 生产加固 FastAPI 服务：证据化问答 + SSE + 处方核验 + 安全治理 + 可观测闭环。"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from tcm_kg.agent.graph import RuleBasedAgent, ToolLoopAgent
from tcm_kg.agent.safety import redact_pii
from tcm_kg.agent.sanitizer import sanitize_formula, sanitize_herb
from tcm_kg.agent.tools import AgentTools
from tcm_kg.agent.vision import (
    VisionExtractor,
    build_vision_extractor_from_settings,
    validate_image_payload,
)
from tcm_kg.api.contracts import (
    ChatRequest,
    ErrorResponse,
    FeedbackRequest,
    PrescriptionAuditRequest,
    PrescriptionAuditResponse,
    PrescriptionImageAuditRequest,
    PrescriptionImageAuditResponse,
    SearchResponse,
)
from tcm_kg.api.contracts import ChatResponse as V1ChatResponse
from tcm_kg.core.logging import get_logger, setup_logging
from tcm_kg.core.settings import ApiSettings
from tcm_kg.core.store import RuntimeStore
from tcm_kg.core.tracing import record_feedback_score

logger = get_logger(__name__)


class ChatResponse(BaseModel):
    """旧版问答响应（保留 /api/chat 向后兼容）。"""

    answer: str
    safety_warning: str | None = None


class _SlidingWindowRateLimiter:
    """按客户端 IP 的轻量 60 秒滑动窗口限流器。"""

    def __init__(self, limit_per_minute: int) -> None:
        self._limit = max(1, limit_per_minute)
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        bucket = self._buckets[key]
        cutoff = now - 60.0
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self._limit:
            return False
        bucket.append(now)
        return True


def _extract_bearer_or_header_key(request: Request) -> str | None:
    direct = request.headers.get("x-api-key")
    if direct:
        return direct.strip()
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def create_app(
    tools: AgentTools,
    agent: ToolLoopAgent | RuleBasedAgent | None = None,
    *,
    api_settings: ApiSettings | None = None,
    store: RuntimeStore | None = None,
    vision_extractor: VisionExtractor | None = None,
    on_shutdown_close: Any | None = None,
) -> FastAPI:
    """应用工厂（支持全依赖注入：tools/agent/api_settings/store）。"""
    cfg = api_settings or ApiSettings()
    setup_logging(dev=(cfg.environment == "development"))
    active_agent: ToolLoopAgent | RuleBasedAgent = (
        agent if agent is not None else RuleBasedAgent(tools)
    )
    runtime_store = store if store is not None else RuntimeStore(cfg.store_path)
    owns_store = store is None
    limiter = _SlidingWindowRateLimiter(cfg.rate_limit_per_minute)
    required_api_key = cfg.api_key.get_secret_value().strip() if cfg.api_key else None
    agent_mode = "langgraph_llm" if isinstance(active_agent, ToolLoopAgent) else "rule_fallback"

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if owns_store:
                runtime_store.close()
            if on_shutdown_close is not None and callable(
                getattr(on_shutdown_close, "close", None)
            ):
                on_shutdown_close.close()

    app = FastAPI(
        title="本草通 TCM AI Knowledge Platform",
        version="2.0.0",
        lifespan=lifespan,
    )

    cors_origins = list(dict.fromkeys([*cfg.cors_origins, "http://127.0.0.1:8000"]))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    _PUBLIC_PATHS = {"/api/health", "/api/v1/health", "/api/v1/ready", "/docs", "/openapi.json"}

    @app.middleware("http")
    async def request_context_and_guards(request: Request, call_next: Any) -> Any:
        request_id = request.headers.get("x-request-id") or uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()

        path = request.url.path
        if path.startswith("/api/") and path not in _PUBLIC_PATHS:
            if required_api_key:
                provided = _extract_bearer_or_header_key(request)
                if provided != required_api_key:
                    err = ErrorResponse(
                        code="UNAUTHORIZED",
                        message="缺少或无效的 API 认证密钥",
                        request_id=request_id,
                    )
                    return JSONResponse(status_code=401, content=err.model_dump())

            client_ip = request.client.host if request.client else "unknown"
            if not limiter.allow(client_ip):
                err = ErrorResponse(
                    code="RATE_LIMITED",
                    message=f"请求过于频繁（上限 {cfg.rate_limit_per_minute} 次/分钟）",
                    request_id=request_id,
                )
                return JSONResponse(status_code=429, content=err.model_dump())

        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        response.headers["x-response-time-ms"] = f"{(time.perf_counter() - started) * 1000:.1f}"
        return response

    @app.exception_handler(ValueError)
    async def value_error(request: Request, exc: ValueError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        body = ErrorResponse(code="VALIDATION_ERROR", message=str(exc), request_id=request_id)
        return JSONResponse(status_code=400, content=body.model_dump())

    @app.exception_handler(TimeoutError)
    async def timeout_error(request: Request, _exc: TimeoutError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        body = ErrorResponse(
            code="REQUEST_TIMEOUT", message="请求处理超时，请稍后重试", request_id=request_id
        )
        return JSONResponse(status_code=504, content=body.model_dump())

    # ---------- 健康与就绪探针 ----------

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/health")
    async def v1_health(request: Request) -> dict[str, str | None]:
        return {"status": "ok", "service": "tcm-kg-api", "request_id": request.state.request_id}

    @app.get("/api/v1/ready")
    async def v1_ready(request: Request) -> JSONResponse:
        ready = await asyncio.to_thread(tools.ready)
        version = await asyncio.to_thread(tools.dataset_version)
        payload = {
            "status": "ready" if ready else "not_ready",
            "dependencies": {"neo4j": "up" if ready else "down"},
            "dataset_version": version,
            "agent_mode": agent_mode,
            "environment": cfg.environment,
            "request_id": request.state.request_id,
        }
        return JSONResponse(status_code=200 if ready else 503, content=payload)

    # ---------- 问答端点（v0 兼容 + v1 证据化 + SSE 流式） ----------

    @app.post("/api/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest) -> ChatResponse:
        result = await asyncio.wait_for(
            active_agent.run(req.question, thread_id=req.thread_id),
            timeout=cfg.request_timeout_seconds,
        )
        warning = result.safety.user_message or (
            "毒性内容警示已随答案给出" if result.safety.level in ("caution", "blocked") else None
        )
        return ChatResponse(answer=result.answer, safety_warning=warning)

    @app.post("/api/v1/chat", response_model=V1ChatResponse)
    async def v1_chat(req: ChatRequest, request: Request) -> V1ChatResponse:
        started = time.perf_counter()
        thread_id = req.thread_id or f"req-{request.state.request_id}"
        result = await asyncio.wait_for(
            active_agent.run(req.question, thread_id=thread_id),
            timeout=cfg.request_timeout_seconds,
        )
        latency_ms = (time.perf_counter() - started) * 1000
        warning = (
            result.safety.user_message
            if result.safety.level in ("caution", "blocked")
            else None
        )
        await asyncio.to_thread(
            runtime_store.record_turn,
            thread_id=thread_id,
            question_redacted=redact_pii(req.question),
            answer=result.answer,
            request_id=request.state.request_id,
            trace_id=result.trace_id,
            safety_level=result.safety.level,
            safety_rules=result.safety.rules,
            evidence_count=len(result.evidence),
            latency_ms=latency_ms,
        )
        return V1ChatResponse(
            answer=result.answer,
            request_id=request.state.request_id,
            trace_id=result.trace_id,
            thread_id=thread_id,
            safety_warning=warning,
            safety=result.safety,
            evidence=result.evidence,
            latency_ms=latency_ms,
        )

    @app.get("/api/v1/chat/stream")
    async def v1_chat_stream(
        request: Request,
        q: str = Query(min_length=1, max_length=2000),
        thread_id: str | None = Query(default=None, max_length=120),
    ) -> StreamingResponse:
        """SSE 流式协议：真实工具证据 → 安全决策 → 增量 token → 完整 answer → done。"""
        effective_thread = thread_id or f"sse-{request.state.request_id}"

        async def events() -> AsyncIterator[str]:
            started = time.perf_counter()
            final_payload: dict[str, Any] | None = None
            async for item in active_agent.stream(q, thread_id=effective_thread):
                ev_type = item["event"]
                data = item["data"]
                if ev_type == "answer":
                    data = {**data, "request_id": request.state.request_id}
                    final_payload = data
                payload = json.dumps(data, ensure_ascii=False)
                yield f"event: {ev_type}\ndata: {payload}\n\n"
            if final_payload is not None:
                safety_obj = final_payload.get("safety") or {}
                await asyncio.to_thread(
                    runtime_store.record_turn,
                    thread_id=effective_thread,
                    question_redacted=redact_pii(q),
                    answer=str(final_payload.get("answer") or ""),
                    request_id=request.state.request_id,
                    trace_id=final_payload.get("trace_id"),
                    safety_level=str(safety_obj.get("level") or "unknown"),
                    safety_rules=list(safety_obj.get("rules") or []),
                    evidence_count=len(final_payload.get("evidence") or []),
                    latency_ms=(time.perf_counter() - started) * 1000,
                )

        return StreamingResponse(events(), media_type="text/event-stream")

    # ---------- 检索、处方核验、实体与图谱端点 ----------

    @app.post("/api/v1/audit/prescription", response_model=PrescriptionAuditResponse)
    async def v1_audit_prescription(
        req: PrescriptionAuditRequest, request: Request
    ) -> PrescriptionAuditResponse:
        """五重确定性处方安全核验（L1 生品 / 十八反十九畏 / 中西药相互作用 / 妊娠 / 毒性）。"""
        raw = await asyncio.to_thread(
            tools.audit_prescription,
            req.herbs,
            western_drugs=req.western_drugs,
            patient_pregnant=req.patient_pregnant,
        )
        return PrescriptionAuditResponse(
            **raw,
            request_id=request.state.request_id,
        )

    @app.post("/api/v1/audit/prescription-image", response_model=PrescriptionImageAuditResponse)
    async def v1_audit_prescription_image(
        req: PrescriptionImageAuditRequest, request: Request
    ) -> PrescriptionImageAuditResponse:
        """多模态处方照片核验：先严格校验图像，再由 VLM 抽药，最终走确定性五重安全核验。"""
        validate_image_payload(req.image_base64, req.mime_type)
        if vision_extractor is None:
            raise HTTPException(
                status_code=503,
                detail="视觉模型未配置，请配置支持多模态的 TCM_LLM__* 网关后重试",
            )
        ocr = await asyncio.wait_for(
            vision_extractor.extract(req.image_base64, req.mime_type),
            timeout=cfg.request_timeout_seconds,
        )
        all_drugs = list(dict.fromkeys([*ocr.western_drugs, *req.extra_western_drugs]))
        pregnant = bool(req.patient_pregnant or ocr.patient_pregnant)
        raw_audit = await asyncio.to_thread(
            tools.audit_prescription,
            ocr.herbs,
            western_drugs=all_drugs,
            patient_pregnant=pregnant,
        )
        return PrescriptionImageAuditResponse(
            ocr=ocr.model_dump(),
            audit=PrescriptionAuditResponse(**raw_audit, request_id=request.state.request_id),
            request_id=request.state.request_id,
        )

    @app.get("/api/v1/search", response_model=SearchResponse)
    async def v1_search(
        request: Request,
        q: str = Query(min_length=1, max_length=200),
        limit: int = Query(default=10, ge=1, le=100),
    ) -> SearchResponse:
        results = await asyncio.to_thread(tools.search_evidence, q, limit)
        return SearchResponse(query=q, results=results, request_id=request.state.request_id)

    @app.get("/api/v1/entities/{label}/{name}/neighbors")
    async def v1_neighbors(
        label: str,
        name: str,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        neighbors = await asyncio.to_thread(tools.entity_neighbors, label, name, limit)
        return {"label": label, "name": name, "neighbors": neighbors}

    @app.get("/api/v1/entities/{label}/{name}")
    async def v1_entity(label: str, name: str) -> dict[str, Any]:
        if label == "Herb":
            detail = await asyncio.to_thread(tools.get_herb, name)
            if detail is not None:
                detail = sanitize_herb(detail)
        elif label == "Formula":
            detail = await asyncio.to_thread(tools.get_formula, name)
            if detail is not None:
                detail = sanitize_formula(detail, detail.get("_components") or [])
        else:
            rows = await asyncio.to_thread(tools.search_entities, name, 20)
            detail = next(
                (row for row in rows if row.get("label") == label and row.get("name") == name),
                None,
            )
        if detail is None:
            raise HTTPException(status_code=404, detail=f"实体不存在：{label}/{name}")
        return {"label": label, "name": name, "entity": detail}

    @app.get("/api/v1/stats")
    async def v1_stats(request: Request) -> dict[str, Any]:
        stats = await asyncio.to_thread(tools.graph_stats)
        fb = await asyncio.to_thread(runtime_store.feedback_summary)
        return {**stats, "feedback": fb, "request_id": request.state.request_id}

    @app.post("/api/v1/feedback", status_code=202)
    async def v1_feedback(payload: FeedbackRequest, request: Request) -> dict[str, Any]:
        req_id = payload.request_id or request.state.request_id
        feedback_id = await asyncio.to_thread(
            runtime_store.save_feedback,
            request_id=req_id,
            trace_id=payload.trace_id,
            rating=payload.rating,
            grounded=payload.grounded,
            safe=payload.safe,
            comment=payload.comment,
        )
        langfuse_logged = await asyncio.to_thread(
            record_feedback_score,
            trace_id=payload.trace_id,
            rating=payload.rating,
            grounded=payload.grounded,
            safe=payload.safe,
            comment=payload.comment,
        )
        logger.info(
            "feedback_received",
            feedback_id=feedback_id,
            request_id=req_id,
            trace_id=payload.trace_id,
            rating=payload.rating,
            langfuse_logged=langfuse_logged,
        )
        return {
            "accepted": True,
            "feedback_id": feedback_id,
            "langfuse_logged": langfuse_logged,
            "request_id": request.state.request_id,
        }

    @app.get("/api/v1/sessions")
    async def v1_sessions(
        request: Request, limit: int = Query(default=50, ge=1, le=200)
    ) -> dict[str, Any]:
        items = await asyncio.to_thread(runtime_store.list_sessions, limit)
        return {"sessions": items, "request_id": request.state.request_id}

    @app.get("/api/v1/sessions/{thread_id}")
    async def v1_session_detail(thread_id: str, request: Request) -> dict[str, Any]:
        messages = await asyncio.to_thread(runtime_store.get_session_messages, thread_id)
        return {
            "thread_id": thread_id,
            "messages": messages,
            "request_id": request.state.request_id,
        }

    # ---------- v0 兼容端点（F3 双点掩码） ----------

    @app.get("/api/herb/{name}")
    async def herb_detail(name: str) -> dict[str, Any]:
        """药材详情（F3：出口再消毒）。"""
        detail = await asyncio.to_thread(tools.get_herb, name)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"药材不存在：{name}")
        return sanitize_herb(detail)

    @app.get("/api/formula/{name}")
    async def formula_detail(name: str) -> dict[str, Any]:
        """方剂详情（F3：出口再消毒）。"""
        detail = await asyncio.to_thread(tools.get_formula, name)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"方剂不存在：{name}")
        return sanitize_formula(detail, detail.get("_components") or [])

    @app.get("/api/graph")
    async def graph(limit: int = Query(default=120, ge=1, le=2000)) -> dict[str, Any]:
        """图谱可视化数据（节点 + 边，受 max_graph_limit 约束）。"""
        capped = min(limit, cfg.max_graph_limit)
        return await asyncio.to_thread(tools.graph_snapshot, capped)

    frontend_dir = Path(__file__).resolve().parents[4] / "frontend"
    if frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")

    return app


def create_default_app() -> FastAPI:
    """生产工厂：按存储后端装配 Neo4j/SQLite + LangGraph Agent + 多模态处方抽取器。"""
    from tcm_kg.core.settings import ApiSettings
    from tcm_kg.graphdb import build_store_from_settings
    from tcm_kg.pipeline.llm import build_llm_from_settings

    try:
        from tcm_kg.core.settings import get_settings

        api_cfg = get_settings().api
    except Exception:  # noqa: BLE001
        api_cfg = ApiSettings()

    repo = build_store_from_settings()
    tools = AgentTools(repo, allow_raw_cypher=False)
    vision = build_vision_extractor_from_settings()
    try:
        llm = build_llm_from_settings()
        agent: ToolLoopAgent | RuleBasedAgent = ToolLoopAgent(
            llm,
            tools,
            max_steps=api_cfg.max_chat_steps,
            step_timeout_seconds=api_cfg.request_timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 LLM 未配置 → 规则 Agent
        logger.warning("llm_unavailable_fallback_rule_agent", error=str(exc)[:200])
        agent = RuleBasedAgent(tools)
    return create_app(
        tools,
        agent,
        api_settings=api_cfg,
        vision_extractor=vision,
        on_shutdown_close=repo,
    )
