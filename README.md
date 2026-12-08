# KGGraphRAG · 本草通 2.0

**安全优先的中医知识图谱 + Agentic GraphRAG 问答系统**——多源中医数据经解析 / 对齐 / 安全门禁入库成可追溯知识图谱，由 FastAPI + LangGraph Agent 提供 Evidence-first 混合检索问答，并叠加确定性临床安全防火墙、MCP 工具网关与处方核验。

> ⚠️ 本系统仅供教学演示与研究展示，**不构成任何医疗建议**；所有临床决策必须由执业医师做出。

## 核心能力

- **Evidence-first GraphRAG**：每条回答带证据 ID、来源与置信度，可回溯到原文
- **三路混合检索 + RRF 融合 + 精排**：lexical / vector / graph 三路召回，RRF 融合后由零依赖 `HybridReranker`（可选 bge-reranker-v2-m3）精排
- **确定性临床安全防火墙**：急症分诊、L1 生品前置拒答、PHI 脱敏、工具出口剂量掩码、出口剂量正则拦截（防模型预训练记忆泄露），安全裁决单调聚合、LLM 无法覆盖
- **可插拔存储**：Neo4j（全文 + HNSW 向量）或零商用许可 SQLite 混合引擎（FTS5 + 余弦 KNN + 邻接表），`TCM_STORAGE__BACKEND` 一键切换
- **MCP 工具网关**：stdio JSON-RPC 2.0，暴露 7 个受控工具（检索 / 药材 / 方剂 / 辨证 / 十八反 / 中西药相互作用 / 处方核验），不暴露裸 Cypher
- **处方核验（文本 + 图片）**：VLM 从处方照片抽取结构化清单，安全裁决始终走确定性 `audit_prescription`；照片做 MIME/魔数白名单与 10MB 上限校验
- **黄金集离线评测门禁**：`tcm eval` 对 18 条机器可读用例强制「0 剂量泄露 + 关键安全 100% + 通过率 ≥ 阈值」，并已接入 CI
- **可观测与反馈**：Langfuse trace、`trace_id` 贯穿、用户反馈评分与审计日志（SQLite RuntimeStore）

## 架构

```text
数据源(5+，许可分级) → pipeline(download/parse/extract/align/load/reindex)
                                   │  L1/L2 安全过滤 · D1/D2 门禁 · DatasetRelease 版本化发布
                                   ▼
                     ontology(15 类实体，Pydantic 单一事实源)
                                   ▼
              graphdb: Neo4j ◄──可插拔──► SQLite(FTS5 + 向量)
                                   ▲
        retrieval: lexical+vector+graph → RRF → reranker
                                   ▲
 API(FastAPI v1, SSE chat) ◄── agent: LangGraph ToolLoopAgent
                                   │        triage → agent ↔ tools → finalize
                                   │        RuleBasedAgent 离线降级
                                   ▼
                    safety 防火墙 + sanitizer 出口消毒
                                   │
        ┌─────────────┬───────────┴────────┬──────────────┐
   frontend(原生)   MCP 网关(7 工具)   tcm eval(CI 门禁)  Langfuse
```

## 快速开始

**前置**：Python ≥ 3.13、[uv](https://docs.astral.sh/uv/)、Docker（Neo4j 可选，SQLite 模式可不装）。

```bash
# 1. 环境配置（必填 LLM 三项，否则启动即报错）
cp .env.example backend/.env
#    编辑 backend/.env：TCM_LLM__BASE_URL / TCM_LLM__API_KEY / TCM_LLM__MODEL

# 2a. Docker 一键起（Neo4j + backend + frontend 三服务）
make up && make init-db          # Windows: scripts\tasks.ps1 up / init-db

# 2b. 或本地裸跑（SQLite 模式无需 Docker）
cd backend && uv sync && uv run tcm serve

# 3. 灌数据并建向量索引（Neo4j 模式）
uv run tcm download && uv run tcm parse && uv run tcm extract
uv run tcm align && uv run tcm load && uv run tcm reindex

# 4. 质量门禁（= lint + typecheck + test）
make check
```

### 服务端口

| 服务 | 端口 | 说明 |
|---|---|---|
| backend (FastAPI) | 8000 | `tcm serve`，同时静态托管 `frontend/` |
| frontend (nginx) | 3000 | compose 模式；`/api/` 反代 backend |
| Neo4j HTTP / Bolt | 7474 / 7687 | 容器名 `tcm-kgs-neo4j`，默认库密码见 `.env` |
| Langfuse（可选） | 3001 | `make up-observability` 额外启动 |

### 关键环境变量（`backend/.env`）

| 变量 | 作用 |
|---|---|
| `TCM_LLM__BASE_URL` / `__API_KEY` / `__MODEL` | **必填**，LLM 接入 |
| `TCM_STORAGE__BACKEND` | `neo4j`（默认）或 `sqlite`（零依赖模式） |
| `TCM_NEO4J__URI/USER/PASSWORD/DATABASE` | Neo4j 连接，默认对齐本地 compose |
| `TCM_EMBEDDING__MODEL_NAME` | 默认 `BAAI/bge-m3`，dim=1024 |
| `TCM_API__API_KEY` / `__RATE_LIMIT_PER_MINUTE` | API 鉴权与限流（可选） |
| `LANGFUSE_HOST/PUBLIC_KEY/SECRET_KEY` | 可观测（可选） |

> compose 的 `NEO4J_PASSWORD` 读**根目录** `.env`；后端配置读 `backend/.env`，两者不要混放。

## 后端模块地图（`backend/src/tcm_kg/`）

| 模块 | 职责 |
|---|---|
| `agent/` | LangGraph 状态机（`graph.py`，多轮记忆/步骤上限/单调安全裁决/后置剂量防火墙 + 无 LLM 降级）、`safety.py` 确定性防火墙、`sanitizer.py` 出口消毒、`vision.py` 处方照片 OCR |
| `api/` | FastAPI v1：chat（含 SSE）、处方核验（文本+图片）、search、entities、stats、feedback、sessions、graph 快照；可选 API Key、限流、CORS |
| `core/` | `settings.py`（`TCM_` 前缀 pydantic-settings）、structlog、Langfuse tracing、`store.py` SQLite 运行时存储（反馈/会话/审计） |
| `graphdb/` | `repo.py` Neo4j 幂等 MERGE + 全文/HNSW + DatasetRelease；`sqlite_store.py` 混合引擎；`build_store_from_settings()` 统一入口 |
| `ontology/` | Pydantic 本体单一事实源：15 类实体、关系、枚举、来源链、schema 导出（`VERSION` 独立演进） |
| `pipeline/` | 离线管线：5 源注册与许可分级、下载/解析、LLM 抽取、对齐、bge-m3 嵌入、L1/L2 安全过滤 + D1/D2 门禁 + 版本化入库、`reindex.py` 语义卡→HNSW |
| `retrieval/` | `hybrid.py` 三路召回 RRF；`reranker.py` 权威源加权精排 |
| `eval/` | 黄金集评测引擎：离线 RuleBasedAgent + InMemoryClinicalRepo，live 连 Neo4j；硬门禁 `gate_passed` |
| `mcp_server.py` | MCP stdio 网关，7 个受控工具 |
| `cli.py` | Typer 入口 `tcm`：`download / parse / extract / align / load / reindex / chat / serve / eval / mcp` |

## 前端（`frontend/`）

原生 HTML + CSS + ES Modules，**零框架零构建**：知识图谱浏览器（手写 SVG 力导布局）、流式聊天、处方核验（文本/图片）、证据抽屉、反馈评分。同源部署时直接调 `/api/v1/*`；`tcm serve` 下随 API 一起托管，compose 下由 nginx 提供并反代。

## 测试与 CI

```bash
make check        # ruff + mypy strict + pytest
uv run tcm eval --offline --min-pass-rate 0.90   # 黄金集 + 临床安全硬门禁
```

CI（`.github/workflows/ci.yml`，**CI Quality & Clinical Safety Gate**）在每次 push/PR 上执行：`uv sync → ruff → mypy → pytest → tcm eval --offline`，任一失败即红。

- 黄金集：`docs/eval/golden-set-v1.jsonl`（18 条机器可读用例；`docs/eval/golden-set-v0.md` 为 26 题种子集）
- 测试覆盖：agent（含 safety）、api、cli、core、ontology、pipeline、retrieval、MCP 与评估门禁

## 数据源与许可

`data/curated/` 下的人工安全清单（毒性药、十八反、十九畏、妊娠禁忌、中西药相互作用、经典条文）**随库版本化**，修改需注明官方来源；`data/raw|parsed|extracted` 等中间产物**不入库**。

| 数据源 | 许可 |
|---|---|
| SymMap v2.0 | 非商用 |
| BATMAN-TCM 2.0 | CC BY-NC（非商用） |
| nmm-data 2020 药典 616 条 | CC BY 4.0 |
| OpenKG 174 方剂 | 署名 |
| GB/T 15657-2021 | 署名 |

发布时按许可分级过滤（commercial profile 仅放行 `commercial_safe` 源）。

## 文档索引

- `docs/PROJECT_TUTORIAL.md` — 先懂架构再读源码
- `docs/项目精讲.md` — 设计取舍精讲
- `docs/MASTER_PLAN.md` — 总体执行计划与 ADR（Python 3.13 + Neo4j 2025 + LangGraph）
- `docs/PRODUCTION_DESIGN.md` — 生产级设计
- `docs/ontology-design.md` — 本体设计规范
- `docs/eval/` — 黄金评测集
- `docs/INTERVIEW_PREP.md` — 面试准备
- `CONTRIBUTING.md` — 贡献规范（`make check` 门禁、数据入库策略）

> `DeepEavl/` 与 `smilt/` 为学习用实验脚本，主代码不依赖；生产评估以 `tcm eval` 为准。

## 许可证

代码采用 [MIT](LICENSE)。第三方中医资料的版权与使用范围以各数据源许可为准，本项目不主张任何临床用途。
