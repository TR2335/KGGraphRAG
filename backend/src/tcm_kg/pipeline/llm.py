"""LLM 结构化输出客户端抽象（C4.2）。

- StructuredLLM：最小协议（按 Pydantic 模型抽取），测试注入 FakeLLM；
- LangChainStructuredLLM：OpenAI 兼容接口实现（ADR-006：原生 Structured Outputs，
  method="json_schema"；不兼容的网关可退 method="function_calling"）。
"""

from typing import Any, Protocol

from pydantic import BaseModel


class ExtractionResult(BaseModel):
    """一次抽取调用结果 + 用量信息（可缺失）。"""

    data: BaseModel
    tokens: int | None = None


class StructuredLLM(Protocol):
    """结构化抽取协议：文本 + 目标模型 → 模型实例。"""

    async def extract(self, model_cls: type[BaseModel], system: str, user: str) -> ExtractionResult:
        """执行一次抽取；失败抛异常（重试由编排层负责）。"""
        ...


class LangChainStructuredLLM:
    """基于 langchain-openai 的实现（ChatOpenAI 原生 structured output）。

    settings 需已配置 llm 分组（TCM_LLM__* 环境变量或 backend/.env）。
    """

    def __init__(self, base_url: str, api_key: str, model: str, temperature: float = 0.1):
        from langchain_openai import ChatOpenAI
        from pydantic import SecretStr

        self._llm = ChatOpenAI(
            base_url=base_url,
            api_key=SecretStr(api_key),
            model=model,
            temperature=temperature,
        )

    async def extract(self, model_cls: type[BaseModel], system: str, user: str) -> ExtractionResult:
        from langchain_core.messages import HumanMessage, SystemMessage

        runnable = self._llm.with_structured_output(model_cls, include_raw=True)
        result: dict[str, Any] = await runnable.ainvoke(
            [SystemMessage(content=system), HumanMessage(content=user)]
        )
        data = result["parsed"]
        if data is None:
            raise ValueError(f"LLM 未产出合法结构化输出：{result.get('parsing_error')}")
        raw = result.get("raw")
        tokens = None
        usage = getattr(raw, "usage_metadata", None)
        if isinstance(usage, dict):
            tokens = usage.get("total_tokens")
        return ExtractionResult(data=data, tokens=tokens)

    async def chat(self, messages: list[dict[str, str]]) -> str:
        """纯文本对话（Agent 循环用）。"""
        from langchain_core.messages import (
            AIMessage,
            BaseMessage,
            HumanMessage,
            SystemMessage,
        )

        lc_messages: list[BaseMessage] = []
        for message in messages:
            role, content = message["role"], message["content"]
            if role == "system":
                lc_messages.append(SystemMessage(content=content))
            elif role == "assistant":
                lc_messages.append(AIMessage(content=content))
            else:
                lc_messages.append(HumanMessage(content=content))
        result = await self._llm.ainvoke(lc_messages)
        return str(result.content)


def build_llm_from_settings() -> LangChainStructuredLLM:
    """从全局配置构造（入口 CLI 用；测试不经过此函数）。"""
    from tcm_kg.core.settings import get_settings

    llm = get_settings().llm
    return LangChainStructuredLLM(
        base_url=llm.base_url,
        api_key=llm.api_key.get_secret_value(),
        model=llm.model,
        temperature=llm.temperature,
    )
