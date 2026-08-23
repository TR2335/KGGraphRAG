"""C1 下载器单测：manifest 登记、幂等跳过、legacy 复制（HTTP 全 mock）。"""

import hashlib
import json
from pathlib import Path

import httpx

from tcm_kg.pipeline.download import (
    FileSpec,
    Manifest,
    SourceSpec,
    _sync_legacy_dir,
    download_all,
)


def _client(responses: dict[str, bytes]) -> httpx.Client:
    """构造对 GET url 返回固定内容的 mock client（transport 层替换）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        content = responses.get(request.url.params.get("file", ""), responses.get(str(request.url)))
        if content is None:
            return httpx.Response(404)
        return httpx.Response(200, content=content)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_download_writes_manifest(tmp_path: Path) -> None:
    """下载落盘 + manifest.jsonl 记录 sha256/版本/来源。"""
    spec = SourceSpec(
        name="symmap",
        version="v2.0",
        subdir="symmap",
        files=(FileSpec(url="http://x/file.xlsx?file=a.xlsx", filename="a.xlsx"),),
    )
    with _client({"a.xlsx": b"hello"}) as client:
        from tcm_kg.pipeline.download import _download_source

        manifest = Manifest(tmp_path)
        records = _download_source(client, spec, tmp_path, manifest, force=False)
    assert (tmp_path / "symmap" / "a.xlsx").read_bytes() == b"hello"
    assert len(records) == 1
    manifest.save()
    saved = json.loads((tmp_path / "manifest.jsonl").read_text(encoding="utf-8"))
    assert saved["source"] == "symmap"
    assert saved["sha256"] == hashlib.sha256(b"hello").hexdigest()


def test_download_idempotent_skip(tmp_path: Path) -> None:
    """二次执行：文件未变化 → 跳过，不新增记录。"""
    spec = SourceSpec(
        name="symmap",
        version="v2.0",
        subdir="symmap",
        files=(FileSpec(url="http://x/file.xlsx?file=a.xlsx", filename="a.xlsx"),),
    )
    from tcm_kg.pipeline.download import _download_source

    manifest = Manifest(tmp_path)
    with _client({"a.xlsx": b"hello"}) as client:
        first = _download_source(client, spec, tmp_path, manifest, force=False)
    with _client({"a.xlsx": b"hello"}) as client:
        second = _download_source(client, spec, tmp_path, manifest, force=False)
    assert len(first) == 1
    assert second == []


def test_download_force_overwrites(tmp_path: Path) -> None:
    """--force：内容变化时强制重下并更新 manifest。"""
    spec = SourceSpec(
        name="symmap",
        version="v2.0",
        subdir="symmap",
        files=(FileSpec(url="http://x/file.xlsx?file=a.xlsx", filename="a.xlsx"),),
    )
    from tcm_kg.pipeline.download import _download_source

    manifest = Manifest(tmp_path)
    with _client({"a.xlsx": b"hello"}) as client:
        _download_source(client, spec, tmp_path, manifest, force=False)
    with _client({"a.xlsx": b"changed!"}) as client:
        records = _download_source(client, spec, tmp_path, manifest, force=True)
    assert len(records) == 1
    assert (tmp_path / "symmap" / "a.xlsx").read_bytes() == b"changed!"


def test_legacy_copy(tmp_path: Path) -> None:
    """C1.6：旧项目 txt 复制到 legacy/{zhongyao,fangji}/ 并登记 manifest。"""
    src = tmp_path / "crawler"
    (src / "中药").mkdir(parents=True)
    (src / "方剂").mkdir(parents=True)
    (src / "中药" / "三七.txt").write_text("三七内容", encoding="utf-8")
    (src / "方剂" / "四物汤.txt").write_text("四物汤内容", encoding="utf-8")

    raw = tmp_path / "raw"
    manifest = Manifest(raw)
    copied = _sync_legacy_dir(src, raw, manifest, force=False)
    assert copied == 2
    assert (raw / "legacy" / "zhongyao" / "三七.txt").read_text(encoding="utf-8") == "三七内容"
    assert (raw / "legacy" / "fangji" / "四物汤.txt").exists()
    # 原文件保留（旧项目只读）
    assert (src / "中药" / "三七.txt").exists()

    # 幂等：再跑一遍不重复复制
    again = _sync_legacy_dir(src, raw, manifest, force=False)
    assert again == 0


def test_download_all_stats(tmp_path: Path) -> None:
    """download_all 汇总统计 + legacy 目录缺失不报错。"""
    spec = SourceSpec(
        name="symmap",
        version="v2.0",
        subdir="symmap",
        files=(FileSpec(url="http://x/file.xlsx?file=a.xlsx", filename="a.xlsx"),),
    )

    stats = download_all(
        (spec,),
        tmp_path,
        legacy_src=None,
        client_factory=lambda: _client({"a.xlsx": b"data"}),
    )
    assert stats["downloaded"] == 1
    assert stats["legacy_copied"] == 0
    # manifest 已保存且可再次读入
    assert Manifest(tmp_path).records
