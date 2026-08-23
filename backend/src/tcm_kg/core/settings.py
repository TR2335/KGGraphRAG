"""应用配置（B5）：pydantic-settings 嵌套分组。

环境变量约定：前缀 TCM_ + 嵌套分隔 __，例如
TCM_LLM__API_KEY、TCM_NEO4J__URI、TCM_EMBEDDING__DEVICE。
必填项（LLM 三项）缺失时启动即报 ValidationError 并指明字段路径（B5.3 验收）。
"""

from functools import lru_cache

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMSettings(BaseModel):
    """LLM 服务（OpenAI 兼容接口）。"""

    model_config = ConfigDict(extra="ignore")

    base_url: str = Field(description="OpenAI 兼容 API base_url")
    api_key: SecretStr = Field(description="API Key（必填）")
    model: str = Field(description="模型名")
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)


class Neo4jSettings(BaseModel):
    """Neo4j 连接（默认值对应 docker-compose.yml 本地开发配置）。"""

    model_config = ConfigDict(extra="ignore")

    uri: str = "bolt://localhost:7687"
    user: str = "neo4j"
    password: SecretStr = SecretStr("tcmkg-dev-password")
    database: str = "neo4j"


class EmbeddingSettings(BaseModel):
    """本地嵌入模型（bge-m3，ADR-004）。model_name 支持本地目录路径。"""

    model_config = ConfigDict(extra="ignore")

    model_name: str = r"C:\Users\YX66v\Desktop\Model\bge-m3"
    dim: int = Field(default=1024, ge=1)
    device: str = "cpu"
    batch_size: int = Field(default=32, ge=1)


class ApiSettings(BaseModel):
    """FastAPI 服务（Phase F）。"""

    model_config = ConfigDict(extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])


class ObservabilitySettings(BaseModel):
    """可观测（Langfuse 自托管，经 compose profile 启动）。"""

    model_config = ConfigDict(extra="ignore")

    langfuse_host: str = "http://localhost:3001"
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None


class PipelineSettings(BaseModel):
    """离线数据管线（Phase C）。"""

    model_config = ConfigDict(extra="ignore")

    llm_concurrency: int = Field(default=5, ge=1, description="C4 并发调度上限")
    align_topk: int = Field(default=10, ge=1, description="对齐召回候选数")
    load_batch_size: int = Field(default=1000, ge=1, description="C9 批量入库大小")


class Settings(BaseSettings):
    """全局配置根：llm 必填，其余分组有本地开发默认值。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="TCM_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    llm: LLMSettings = Field(
        # 无 TCM_LLM__* 环境变量时构造即报错，逐项列出缺失字段（B5.3 验收）
        default_factory=lambda: LLMSettings.model_validate({}),
    )
    neo4j: Neo4jSettings = Field(default_factory=Neo4jSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    api: ApiSettings = Field(default_factory=ApiSettings)
    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)
    pipeline: PipelineSettings = Field(default_factory=PipelineSettings)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程级缓存的全局配置。测试请直接构造 Settings 或清理本缓存。"""
    return Settings()
