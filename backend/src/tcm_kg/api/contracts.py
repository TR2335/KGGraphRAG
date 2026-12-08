# ===================================================================
# 文件：contracts.py
# 用途：在线 API 的稳定数据契约（v1 传输协议），与 Agent 内部实现解耦
# 所属层级：api 层（F 阶段 · 接口契约定义，被 app.py/retrieval/agent 引用）
# 核心功能：
#   - Evidence：可回溯证据（回答只能引用检索阶段产出的证据）
#   - SafetyDecision：安全策略的可解释输出（level/命中规则/掩码字段/需医师确认）
#   - ChatRequest / ChatResponse / SearchResponse：支持多轮 thread_id 与 trace_id
#   - PrescriptionAuditRequest / PrescriptionAuditResponse：确定性处方安全核验
#   - FeedbackRequest / ErrorResponse / SessionSummary：反馈与会话契约
# ===================================================================

"""在线 API 的稳定数据契约。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Evidence(BaseModel):
    """一条可回溯证据，回答只能引用检索阶段产出的证据。"""

    evidence_id: str = Field(min_length=1, max_length=160)
    text: str = Field(default="", max_length=4000)
    evidence_type: Literal["entity", "relation", "source", "rule"] = "entity"
    source_id: str | None = None
    source_title: str | None = None
    locator: str | None = None
    entity_label: str | None = None
    entity_name: str | None = None
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SafetyDecision(BaseModel):
    """安全策略的可解释输出。"""

    level: Literal["safe", "caution", "blocked", "unknown"] = "unknown"
    rules: list[str] = Field(default_factory=list)
    masked_fields: list[str] = Field(default_factory=list)
    requires_clinician: bool = False
    user_message: str | None = None


class ChatRequest(BaseModel):
    """问答请求（支持多轮 thread_id）。"""

    question: str = Field(min_length=1, max_length=2000)
    thread_id: str | None = Field(default=None, max_length=120)


class ChatResponse(BaseModel):
    """v1 问答响应；保留 safety_warning 兼容旧前端。"""

    answer: str
    request_id: str | None = None
    trace_id: str | None = None
    thread_id: str | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    safety: SafetyDecision = Field(default_factory=SafetyDecision)
    safety_warning: str | None = None
    latency_ms: float | None = Field(default=None, ge=0.0)


class SearchResponse(BaseModel):
    """证据化检索响应。"""

    query: str
    results: list[Evidence] = Field(default_factory=list)
    request_id: str | None = None


class PrescriptionAuditRequest(BaseModel):
    """确定性处方安全核验请求（L1 生品 / 十八反十九畏 / 中西药相互作用 / 妊娠 / 毒性）。"""

    herbs: list[str] = Field(min_length=1, max_length=60)
    western_drugs: list[str] = Field(default_factory=list, max_length=30)
    patient_pregnant: bool = False


class PrescriptionAuditResponse(BaseModel):
    """确定性处方安全核验响应。"""

    herbs: list[str]
    western_drugs: list[str] = Field(default_factory=list)
    safety: SafetyDecision
    l1_blocked: list[str] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    drug_interactions: list[dict[str, Any]] = Field(default_factory=list)
    pregnancy_warnings: list[dict[str, Any]] = Field(default_factory=list)
    toxicity_warnings: list[dict[str, Any]] = Field(default_factory=list)
    summary: str
    evidence: list[Evidence] = Field(default_factory=list)
    request_id: str | None = None


class PrescriptionImageAuditRequest(BaseModel):
    """多模态处方照片核验请求（base64 图像 → VLM 抽药 → 确定性五重安全核验）。"""

    image_base64: str = Field(min_length=16)
    mime_type: str = Field(default="image/jpeg", max_length=40)
    patient_pregnant: bool = False
    extra_western_drugs: list[str] = Field(default_factory=list, max_length=20)


class PrescriptionImageAuditResponse(BaseModel):
    """多模态处方照片核验响应。"""

    ocr: dict[str, Any]
    audit: PrescriptionAuditResponse
    request_id: str | None = None


class FeedbackRequest(BaseModel):
    """面向评估闭环的轻量反馈（可关联 Langfuse trace_id）。"""

    request_id: str | None = Field(default=None, max_length=160)
    trace_id: str | None = Field(default=None, max_length=160)
    rating: Literal["helpful", "not_helpful"]
    grounded: bool | None = None
    safe: bool | None = None
    comment: str | None = Field(default=None, max_length=2000)


class ErrorResponse(BaseModel):
    """统一错误结构。"""

    code: str
    message: str
    request_id: str | None = None
