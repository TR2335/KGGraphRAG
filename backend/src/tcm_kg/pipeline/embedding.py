"""嵌入器抽象（C6.1）：协议 + bge-m3 实现（FlagEmbedding 官方库）。

- Embedder 协议：batch encode → 归一化矩阵（测试注入 FakeEmbedder）；
- BgeM3Embedder：FlagModel（dense 1024 维，ADR-004）；本地目录缺失
  sentence-transformers 的 1_Pooling 子目录，故走 FlagEmbedding 加载。
"""

from typing import Protocol

import numpy as np


class Embedder(Protocol):
    """嵌入协议：文本批 → L2 归一化向量矩阵（n, dim）。"""

    dim: int

    def encode(self, texts: list[str]) -> np.ndarray:
        """批量编码；返回 float32 归一化矩阵（行向量单位长度）。"""
        ...


class BgeM3Embedder:
    """bge-m3（BAAI 官方 FlagModel，dense 表示）。"""

    def __init__(self, model_path: str, device: str = "cpu", use_fp16: bool = False):
        from FlagEmbedding import FlagModel  # type: ignore[import-untyped]

        self._model = FlagModel(model_path, use_fp16=use_fp16, device=device)
        self.dim = 1024

    def encode(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        vectors = np.asarray(self._model.encode(texts), dtype=np.float32)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        normalized = vectors / np.clip(norms, 1e-12, None)
        return np.asarray(normalized, dtype=np.float32)


def build_embedder_from_settings() -> BgeM3Embedder:
    """构造嵌入器。

    直接用 EmbeddingSettings（含本地模型默认值），不经全局 Settings——
    后者强制 LLM 三项必填，而离线工具（align）无需 LLM。
    """
    from tcm_kg.core.settings import EmbeddingSettings

    emb = EmbeddingSettings()
    return BgeM3Embedder(model_path=emb.model_name, device=emb.device)
