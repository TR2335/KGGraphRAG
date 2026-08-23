"""C1 冷启动数据获取：批量下载 + manifest 登记 + 幂等重跑。

设计要点（MASTER_PLAN C1）：
- 每个数据源注册为 SourceSpec（名称/版本/文件清单/子目录）；
- 下载走 httpx 流式写盘，简单重试（3 次退避），不引额外依赖；
- manifest.jsonl 每文件一行：source/version/filename/url/sha256/size_bytes/downloaded_at；
- 幂等：目标已存在且 sha256 与 manifest 一致则跳过（--force 强制重下）；
- legacy 源为本地目录复制（旧项目已爬 txt），不走 HTTP。

版权注意（A1 §3.3）：CC BY-NC 源（BATMAN-TCM 等）仅学术用途，
manifest 记录 URL 与版本以备 Source 节点登记引用义务。
"""

import hashlib
import json
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx

from tcm_kg.core.logging import get_logger

logger = get_logger(__name__)

_MANIFEST_NAME = "manifest.jsonl"
_RETRY_TIMES = 3
_RETRY_BACKOFF_SECONDS = 2.0
# 部分站点（如 data.openkg.cn）拒绝非浏览器 UA，统一使用浏览器 UA
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


@dataclass(frozen=True, kw_only=True)
class FileSpec:
    """单个待获取文件。"""

    url: str
    filename: str  # 落盘文件名（含扩展名）


@dataclass(frozen=True, kw_only=True)
class SourceSpec:
    """一个冷启动数据源。"""

    name: str  # manifest 中的 source 标识，如 symmap
    version: str
    subdir: str  # data/raw/<subdir>/
    files: tuple[FileSpec, ...] = field(default=())


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Manifest:
    """manifest.jsonl 读写：每行一个文件记录。"""

    def __init__(self, raw_dir: Path) -> None:
        self.path = raw_dir / _MANIFEST_NAME
        self.records: dict[str, dict[str, object]] = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    record: dict[str, object] = json.loads(line)
                    self.records[str(record["filename"])] = record

    def is_unchanged(self, subdir: str, filename: str, path: Path) -> bool:
        """幂等判定：manifest 有记录且本地文件 hash 一致。"""
        record = self.records.get(f"{subdir}/{filename}")
        if record is None or not path.exists():
            return False
        return record.get("sha256") == _sha256(path)

    def upsert(self, record: dict[str, object]) -> None:
        self.records[str(record["filename"])] = record

    def save(self) -> None:
        lines = [json.dumps(r, ensure_ascii=False) for r in self.records.values()]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _download_one(
    client: httpx.Client, spec: FileSpec, dest: Path, *, retries: int = _RETRY_TIMES
) -> None:
    """流式下载单文件到 dest.tmp 再原子改名，失败自动重试。"""
    for attempt in range(1, retries + 1):
        try:
            with client.stream("GET", spec.url, timeout=60.0, follow_redirects=True) as resp:
                resp.raise_for_status()
                tmp = dest.with_suffix(dest.suffix + ".tmp")
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_bytes(1024 * 1024):
                        fh.write(chunk)
            tmp.replace(dest)
            return
        except httpx.HTTPError as exc:
            if attempt == retries:
                raise
            logger.warning("download_retry", url=spec.url, attempt=attempt, error=str(exc))
            time.sleep(_RETRY_BACKOFF_SECONDS * attempt)


def _download_source(
    client: httpx.Client, source: SourceSpec, raw_dir: Path, manifest: Manifest, *, force: bool
) -> list[dict[str, object]]:
    """下载一个源的全部文件并登记 manifest；返回新增记录。"""
    out_dir = raw_dir / source.subdir
    out_dir.mkdir(parents=True, exist_ok=True)
    new_records: list[dict[str, object]] = []
    for spec in source.files:
        dest = out_dir / spec.filename
        if not force and manifest.is_unchanged(source.subdir, spec.filename, dest):
            logger.info("download_skip_unchanged", source=source.name, file=spec.filename)
            continue
        logger.info("download_start", source=source.name, file=spec.filename)
        _download_one(client, spec, dest)
        record = {
            "source": source.name,
            "version": source.version,
            "filename": f"{source.subdir}/{spec.filename}",
            "url": spec.url,
            "sha256": _sha256(dest),
            "size_bytes": dest.stat().st_size,
            "downloaded_at": datetime.now(UTC).isoformat(),
        }
        manifest.upsert(record)
        new_records.append(record)
    return new_records


def _sync_legacy_dir(src: Path, raw_dir: Path, manifest: Manifest, *, force: bool) -> int:
    """C1.6：旧项目已爬 txt 复制到 data/raw/legacy/{zhongyao,fangji}/。

    复制而非移动（旧项目只读保留）；文件数可能上千，逐文件 hash 后登记 manifest。
    """
    copied = 0
    mapping = {"中药": "zhongyao", "方剂": "fangji"}
    for cn_name, subdir in mapping.items():
        src_dir = src / cn_name
        if not src_dir.is_dir():
            logger.warning("legacy_dir_missing", dir=str(src_dir))
            continue
        dest_dir = raw_dir / "legacy" / subdir
        dest_dir.mkdir(parents=True, exist_ok=True)
        for txt in sorted(src_dir.glob("*.txt")):
            dest = dest_dir / txt.name
            if not force and dest.exists() and _sha256(txt) == _sha256(dest):
                continue
            shutil.copy2(txt, dest)
            manifest.upsert(
                {
                    "source": "legacy_crawler",
                    "version": "v1",
                    "filename": f"legacy/{subdir}/{txt.name}",
                    "url": f"local:{src_dir / txt.name}",
                    "sha256": _sha256(dest),
                    "size_bytes": dest.stat().st_size,
                    "downloaded_at": datetime.now(UTC).isoformat(),
                }
            )
            copied += 1
    return copied


def download_all(
    sources: tuple[SourceSpec, ...],
    raw_dir: Path,
    *,
    legacy_src: Path | None = None,
    force: bool = False,
    client_factory: Callable[[], httpx.Client] | None = None,
) -> dict[str, int]:
    """执行全部源下载 + legacy 复制，返回统计。

    client_factory 供测试注入 mock（默认真实 httpx.Client）。
    """
    factory = client_factory or (lambda: httpx.Client(headers={"User-Agent": _BROWSER_UA}))
    stats: dict[str, int] = {"downloaded": 0, "skipped": 0, "legacy_copied": 0}
    raw_dir.mkdir(parents=True, exist_ok=True)
    manifest = Manifest(raw_dir)
    with factory() as client:
        for source in sources:
            before = len(manifest.records)
            records = _download_source(client, source, raw_dir, manifest, force=force)
            stats["downloaded"] += len(records)
            stats["skipped"] += len(source.files) - len(records)
            if records:
                manifest.save()
            logger.info(
                "source_done",
                source=source.name,
                new=len(records),
                total_seen=len(manifest.records) - before,
            )
    if legacy_src is not None:
        stats["legacy_copied"] = _sync_legacy_dir(legacy_src, raw_dir, manifest, force=force)
        manifest.save()
    return stats
