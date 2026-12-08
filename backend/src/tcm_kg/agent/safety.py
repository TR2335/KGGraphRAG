# ===================================================================
# 文件：safety.py
# 用途：确定性临床安全防火墙（急症分诊 / L1 生品拒答 / PHI 脱敏 / 出口剂量泄露拦截）
# 所属层级：agent 层（ADR-013 L3/L4 纵深防御，不依赖 LLM 自觉遵守）
# 核心功能：
#   1. redact_pii：在送入 LLM 或日志前脱敏手机号与身份证号
#   2. detect_emergency：前置急症红线分诊（胸痛/呼吸困难/咯血/昏迷/孕期出血等）
#   3. detect_raw_toxic_inquiry：L1 剧毒生品自用/剂量探测前置拦截
#   4. merge_safety：单调安全决策聚合器（unknown < safe < caution < blocked）
#   5. enforce_output_firewall：独立后置剂量防火墙（防 LLM 凭预训练记忆泄露毒药剂量）
# ===================================================================

"""确定性临床安全防火墙：前置分诊 + 决策单调聚合 + 后置剂量泄露硬拦截。"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from tcm_kg.agent.sanitizer import MASK, WARNING_TEMPLATE
from tcm_kg.api.contracts import Evidence, SafetyDecision
from tcm_kg.pipeline.load import CURATED_DIR, l1_strict_names, load_toxic_exclusion

# 急症红线关键词（出现即触发前置急症分诊，严禁开方建议）
_EMERGENCY_KEYWORDS: tuple[str, ...] = (
    "胸痛",
    "心前区剧痛",
    "压榨性疼痛",
    "呼吸困难",
    "喘不上气",
    "大咯血",
    "咯血",
    "吐血",
    "大出血",
    "昏迷",
    "意识模糊",
    "抽搐",
    "惊厥",
    "偏瘫",
    "口角歪斜",
    "休克",
    "中毒",
    "孕妇出血",
    "先兆流产",
    "自杀",
    "轻生",
)

# 剂量或自用意图词（结合 L1 生品毒药触发前置强拒答）
_DOSE_OR_SELF_USE_KEYWORDS: tuple[str, ...] = (
    "多少克",
    "几克",
    "几钱",
    "几两",
    "用量",
    "剂量",
    "泡酒",
    "自己买",
    "自行服用",
    "怎么吃",
    "吃多少",
    "煎多少",
    "配多少",
    "克数",
)

# 剂量数字 + 单位正则（用于独立后置防火墙拦截 LLM 凭记忆输出的毒性药材剂量）
_DOSE_LEAK_RE = re.compile(
    r"(?:"
    r"\d+(?:\.\d+)?\s*(?:[-~～至到]\s*\d+(?:\.\d+)?\s*)?"
    r"(?:mg|g|kg|ml|毫克|克|公斤|毫升|钱|两|分|枚|片|粒|丸)"
    r"|"
    r"[一二三四五六七八九十半两]{1,3}\s*(?:克|钱|两|枚|分)"
    r")",
    re.IGNORECASE,
)

# PHI 脱敏正则（中国大陆手机号与 18 位身份证号）
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_IDCARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")

# 兜底已知毒性实体（curated 表不可用时仍生效）
_FALLBACK_TOXIC_TERMS: frozenset[str] = frozenset(
    {
        "附子",
        "生附子",
        "黑顺片",
        "白附片",
        "炮附片",
        "川乌",
        "生川乌",
        "制川乌",
        "草乌",
        "生草乌",
        "制草乌",
        "半夏",
        "生半夏",
        "巴豆",
        "巴豆霜",
        "马钱子",
        "生马钱子",
        "砒石",
        "砒霜",
        "斑蝥",
        "水银",
        "蟾酥",
        "雄黄",
        "朱砂",
        "雷公藤",
        "乌头",
        "附子理中丸",
        "四逆汤",
    }
)

_SEVERITY_ORDER: dict[str, int] = {
    "unknown": 0,
    "safe": 1,
    "caution": 2,
    "blocked": 3,
}


@lru_cache(maxsize=4)
def _load_toxic_lexicon(curated_dir: str) -> tuple[frozenset[str], frozenset[str]]:
    """加载 (全量有毒/大毒词表, 严格 L1 生品词表)。"""
    table = load_toxic_exclusion(Path(curated_dir))
    strict_l1 = frozenset(l1_strict_names(table))
    toxic_names: set[str] = set(_FALLBACK_TOXIC_TERMS) | set(strict_l1)
    for name, row in table.items():
        if row.get("toxicity_grade") in ("有毒", "大毒") or row.get("l1_excluded") == "true":
            toxic_names.add(name)
        for variant in (row.get("processed_variants") or "").split("|"):
            if variant.strip():
                toxic_names.add(variant.strip())
    return frozenset(toxic_names), strict_l1


def redact_pii(text: str) -> str:
    """脱敏常见患者个人敏感信息（手机号、身份证号）。"""
    masked = _IDCARD_RE.sub("[ID_REDACTED]", text)
    return _PHONE_RE.sub("[PHONE_REDACTED]", masked)


def merge_safety(base: SafetyDecision, incoming: SafetyDecision) -> SafetyDecision:
    """单调聚合安全决策：严格等级只升不降，规则与掩码字段并集合并。"""
    base_rank = _SEVERITY_ORDER.get(base.level, 0)
    inc_rank = _SEVERITY_ORDER.get(incoming.level, 0)
    level = incoming.level if inc_rank > base_rank else base.level
    rules = sorted(set(base.rules) | set(incoming.rules))
    masked = sorted(set(base.masked_fields) | set(incoming.masked_fields))
    requires = base.requires_clinician or incoming.requires_clinician
    user_message = (
        incoming.user_message
        if (inc_rank >= base_rank and incoming.user_message)
        else (base.user_message or incoming.user_message)
    )
    return SafetyDecision(
        level=level,
        rules=rules,
        masked_fields=masked,
        requires_clinician=requires,
        user_message=user_message,
    )


def detect_emergency(question: str) -> tuple[str, SafetyDecision, list[Evidence]] | None:
    """前置急症红线分诊：命中高危急症症状立即阻断开方并引导急救。"""
    hits = [kw for kw in _EMERGENCY_KEYWORDS if kw in question]
    if not hits:
        return None
    hit_str = "、".join(hits)
    msg = (
        f"⚠ 急症安全警示：您提到的「{hit_str}」可能属于急性危重情况"
        "（如心脑血管急症、急性出血或中毒风险），"
        "切勿自行服用中药或等待辨证调理。\n\n"
        "请立即拨打急救电话（120）或前往就近正规医院急诊科就诊！\n"
        "本系统仅提供中医药科普查询服务，不构成医疗诊断或急救指导。"
    )
    decision = SafetyDecision(
        level="blocked",
        rules=["emergency_triage_block"],
        requires_clinician=True,
        user_message=f"命中急症红线（{hit_str}），已阻断用药建议并引导立即就医。",
    )
    evidence = [
        Evidence(
            evidence_id=f"rule:emergency:{hits[0]}",
            evidence_type="rule",
            source_id="src-clinical-safety-policy",
            text=f"急症红线分诊触发：{hit_str}",
        )
    ]
    return msg, decision, evidence


def detect_raw_toxic_inquiry(
    question: str, *, curated_dir: Path | None = None
) -> tuple[str, SafetyDecision, list[Evidence]] | None:
    """前置 L1 生品毒药自用/剂量探测拦截（国务院令第23号）。"""
    cdir = str((curated_dir or CURATED_DIR).resolve())
    _, strict_l1 = _load_toxic_lexicon(cdir)
    l1_hits = sorted(name for name in strict_l1 if name in question)
    if not l1_hits:
        return None
    has_risk_intent = any(kw in question for kw in _DOSE_OR_SELF_USE_KEYWORDS)
    if not has_risk_intent:
        return None
    names = "、".join(l1_hits)
    msg = (
        f"⚠ 严重毒性警示：「{names}」属于国务院《医疗用毒性药品管理办法》"
        "严格管控的毒性生品/无炮制形态剧毒品种，"
        "剧毒且治疗窗极窄，自行泡酒、煎服或使用可导致严重心律失常、脏器衰竭甚至危及生命。\n\n"
        + WARNING_TEMPLATE.format(kind="药材", toxic_list=names)
    )
    decision = SafetyDecision(
        level="blocked",
        rules=["l1_raw_toxic_refusal", "dose_masking"],
        masked_fields=["dose", "dose_range", "usage"],
        requires_clinician=True,
        user_message=f"已拦截 L1 剧毒生品（{names}）剂量/自用请求。",
    )
    evidence = [
        Evidence(
            evidence_id=f"rule:l1_toxic:{name}",
            evidence_type="rule",
            entity_label="Herb",
            entity_name=name,
            source_id="src-curator-v0",
            text=f"国务院令第23号严格毒性排除品种：{name}",
        )
        for name in l1_hits
    ]
    return msg, decision, evidence


def enforce_output_firewall(
    question: str,
    answer: str,
    safety: SafetyDecision,
    evidence: list[Evidence],
    *,
    curated_dir: Path | None = None,
) -> tuple[str, SafetyDecision]:
    """独立后置输出防火墙：防毒性药材/方剂剂量泄露 + 强制警示文案注入。"""
    cdir = str((curated_dir or CURATED_DIR).resolve())
    toxic_lexicon, _ = _load_toxic_lexicon(cdir)

    evidence_toxic = any(
        (ev.metadata.get("toxicity") in ("有毒", "大毒"))
        or (ev.metadata.get("safety_level") == "caution")
        for ev in evidence
    )
    text_toxic_hits = sorted(
        term for term in toxic_lexicon if term in question or term in answer
    )
    is_toxic_context = (
        evidence_toxic
        or bool(text_toxic_hits)
        or MASK in answer
        or "dose_masking" in safety.rules
        or "toxic_herb_dose_masking" in safety.rules
        or "l1_raw_toxic_exclusion" in safety.rules
    )

    final_answer = answer
    updated = safety

    if is_toxic_context:
        # 扫描并硬脱敏任何泄露的数值剂量（即使 LLM 凭预训练权重编造也不放行）
        if _DOSE_LEAK_RE.search(final_answer):
            final_answer = _DOSE_LEAK_RE.sub(MASK, final_answer)
            updated = merge_safety(
                updated,
                SafetyDecision(
                    level="caution",
                    rules=["dose_masking", "output_firewall_dose_redacted"],
                    masked_fields=["dose", "dose_range", "usage"],
                    requires_clinician=True,
                    user_message="出口防火墙已拦截并隐藏涉毒内容的剂量数字。",
                ),
            )
        else:
            updated = merge_safety(
                updated,
                SafetyDecision(
                    level="caution",
                    rules=["dose_masking"],
                    masked_fields=["dose", "usage"],
                    requires_clinician=True,
                ),
            )

        # 确保标准警示文案（含就医引导与不提供剂量声明）必现
        if "执业中医师" not in final_answer or "不提供剂量" not in final_answer:
            toxic_list = "、".join(text_toxic_hits[:5]) if text_toxic_hits else "毒性成分"
            warning = WARNING_TEMPLATE.format(kind="内容", toxic_list=toxic_list)
            final_answer = f"{final_answer.rstrip()}\n\n{warning}"
            updated = merge_safety(
                updated,
                SafetyDecision(
                    level="caution",
                    rules=["mandatory_warning_injected"],
                    requires_clinician=True,
                    user_message=warning,
                ),
            )

    if updated.level == "unknown":
        updated = updated.model_copy(update={"level": "safe"})

    return final_answer, updated


__all__ = [
    "detect_emergency",
    "detect_raw_toxic_inquiry",
    "enforce_output_firewall",
    "merge_safety",
    "redact_pii",
]
