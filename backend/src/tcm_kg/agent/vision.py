# ===================================================================
# 文件：vision.py
# 用途：多模态处方照片 OCR 抽取器（VLM 只负责结构化抽药，安全判定全走确定性规则引擎）
# 所属层级：agent 层（Phase 3 · 处方拍照核验工作流）
# 安全边界：
#   - 严格校验图片 MIME 白名单（jpeg/png/webp）、10MB 体积上限与魔数防伪造
#   - VLM 仅输出 {herbs, western_drugs, patient_pregnant, raw_text, confidence}
#   - 所有 L1 毒性排除 / 十八反十九畏 / 中西药相互作用 / 妊娠禁忌
#     均由 AgentTools.audit_prescription 裁决
# ===================================================================

"""多模态处方照片 OCR 抽取器（VLM 抽取 + 确定性安全核验分离）。"""

from __future__ import annotations

import base64
import json
import re
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, Field

from tcm_kg.core.logging import get_logger

logger = get_logger(__name__)

ALLOWED_IMAGE_MIMES: frozenset[str] = frozenset({"image/jpeg", "image/png", "image/webp"})
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB

_OCR_SYSTEM_PROMPT = (
    "你是医疗处方结构化识别助手。请从处方/药袋照片中提取药材与西药清单，严格返回 JSON 对象：\n"
    '{"herbs": ["中药名1", ...], "western_drugs": ["西药通用名1", ...], '
    '"patient_pregnant": false, "patient_notes": null, "raw_text": "识别原文", "confidence": 0.9}\n'
    "规则：只提取图片中可见药名，禁止猜测或补充未出现的药材，不输出任何医疗建议或剂量推荐。"
)

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


class PrescriptionOCRResult(BaseModel):
    """VLM 处方图像抽取结构化结果（仅实体抽取，不含安全裁决）。"""

    herbs: list[str] = Field(default_factory=list)
    western_drugs: list[str] = Field(default_factory=list)
    patient_pregnant: bool = False
    patient_notes: str | None = None
    raw_text: str = ""
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


def validate_image_payload(image_base64: str, mime_type: str) -> tuple[str, bytes]:
    """校验 MIME 类型、base64 合法性、体积上限与图片魔数，返回 (纯净base64, 原始字节)。"""
    norm_mime = mime_type.strip().lower()
    if norm_mime not in ALLOWED_IMAGE_MIMES:
        raise ValueError(f"不支持的图片格式：{mime_type!r}（仅支持 jpeg/png/webp）")

    raw_b64 = image_base64.strip()
    if raw_b64.startswith("data:") and "," in raw_b64:
        raw_b64 = raw_b64.split(",", 1)[1].strip()
    try:
        decoded = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("图片 base64 编码无效") from exc

    if not decoded:
        raise ValueError("图片内容为空")
    if len(decoded) > MAX_IMAGE_BYTES:
        raise ValueError("图片大小超过 10MB 上限")

    if norm_mime == "image/jpeg" and not decoded.startswith(b"\xff\xd8\xff"):
        raise ValueError("文件内容与 image/jpeg 魔数不匹配")
    if norm_mime == "image/png" and not decoded.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("文件内容与 image/png 魔数不匹配")
    if norm_mime == "image/webp" and not (
        len(decoded) >= 12 and decoded[:4] == b"RIFF" and decoded[8:12] == b"WEBP"
    ):
        raise ValueError("文件内容与 image/webp 魔数不匹配")

    return raw_b64, decoded


def parse_ocr_json(raw_content: str) -> PrescriptionOCRResult:
    """容错解析 VLM 输出的 JSON（兼容 ```json 代码块包裹）。"""
    text = raw_content.strip()
    match = _JSON_BLOCK_RE.search(text)
    if match:
        text = match.group(1)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"视觉模型未返回合法 JSON：{raw_content[:160]}") from exc
    if not isinstance(payload, dict):
        raise ValueError("视觉模型返回结构不是 JSON 对象")
    return PrescriptionOCRResult.model_validate(payload)


class VisionExtractor(Protocol):
    """多模态处方图像抽取协议（生产用 OpenAIVisionExtractor，测试可注入 Fake）。"""

    async def extract(self, image_base64: str, mime_type: str) -> PrescriptionOCRResult: ...


class OpenAIVisionExtractor:
    """基于 OpenAI 兼容多模态接口的处方照片抽取器（支持 Qwen-VL / GPT-4o / Gemini）。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_seconds

    async def extract(self, image_base64: str, mime_type: str) -> PrescriptionOCRResult:
        clean_b64, _ = validate_image_payload(image_base64, mime_type)
        data_url = f"data:{mime_type.strip().lower()};base64,{clean_b64}"
        body: dict[str, Any] = {
            "model": self._model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": _OCR_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "请提取该处方照片中的全部中药名与西药名。"},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ],
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{self._base_url}/chat/completions", json=body, headers=headers
            )
            resp.raise_for_status()
            data = resp.json()
        content = str(data["choices"][0]["message"]["content"])
        return parse_ocr_json(content)


def build_vision_extractor_from_settings() -> OpenAIVisionExtractor | None:
    """从全局 LLM 配置构造视觉抽取器；未配置密钥时返回 None。"""
    try:
        from tcm_kg.core.settings import get_settings

        llm = get_settings().llm
        key = llm.api_key.get_secret_value().strip()
        if key.lower() in {"", "unset", "sk-your-key-here"}:
            return None
        return OpenAIVisionExtractor(
            base_url=llm.base_url,
            api_key=key,
            model=llm.model,
        )
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "ALLOWED_IMAGE_MIMES",
    "MAX_IMAGE_BYTES",
    "OpenAIVisionExtractor",
    "PrescriptionOCRResult",
    "VisionExtractor",
    "build_vision_extractor_from_settings",
    "parse_ocr_json",
    "validate_image_payload",
]
