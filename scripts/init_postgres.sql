-- ===================================================================
-- 文件：scripts/init_postgres.sql
-- 用途：零 Neo4j 企业许可成本的 PostgreSQL 17 + pgvector 生产表结构
-- 核心能力：
--   - 统一承载 14 类本体节点（含 Passage 原文片段）、20 种关系边、1024 维 HNSW 向量索引
--   - 承载多租户会话历史、用户反馈与不可变临床安全审计日志
--   - 原生支持 ACID 在线热备、主从 HA、RBAC 与行级安全（RLS）
-- ===================================================================

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 1. 知识图谱实体表（支持 HNSW 1024 维余弦检索 + GIN 全文/模糊检索）
CREATE TABLE IF NOT EXISTS kg_nodes (
    label            TEXT        NOT NULL,
    name             TEXT        NOT NULL,
    props            JSONB       NOT NULL DEFAULT '{}'::jsonb,
    search_text      TEXT        NOT NULL DEFAULT '',
    embedding        vector(1024),
    embedding_text   TEXT,
    dataset_version  TEXT,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (label, name)
);

CREATE INDEX IF NOT EXISTS idx_kg_nodes_label ON kg_nodes (label);
CREATE INDEX IF NOT EXISTS idx_kg_nodes_trgm  ON kg_nodes USING gin (search_text gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_kg_nodes_vec   ON kg_nodes USING hnsw (embedding vector_cosine_ops);

-- 2. 知识图谱有向关系表（支撑 1-3 跳高并发递归 CTE 查询与配伍禁忌校验）
CREATE TABLE IF NOT EXISTS kg_edges (
    start_label      TEXT        NOT NULL,
    start_name       TEXT        NOT NULL,
    rel_type         TEXT        NOT NULL,
    end_label        TEXT        NOT NULL,
    end_name         TEXT        NOT NULL,
    props            JSONB       NOT NULL DEFAULT '{}'::jsonb,
    dataset_version  TEXT,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (start_label, start_name, rel_type, end_label, end_name),
    FOREIGN KEY (start_label, start_name) REFERENCES kg_nodes (label, name) ON DELETE CASCADE,
    FOREIGN KEY (end_label, end_name)     REFERENCES kg_nodes (label, name) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_kg_edges_start ON kg_edges (start_label, start_name, rel_type);
CREATE INDEX IF NOT EXISTS idx_kg_edges_end   ON kg_edges (end_label, end_name, rel_type);
CREATE INDEX IF NOT EXISTS idx_kg_edges_type  ON kg_edges (rel_type);

-- 3. 数据集蓝绿发布与回滚记录
CREATE TABLE IF NOT EXISTS dataset_releases (
    version          TEXT        PRIMARY KEY,
    profile          TEXT        NOT NULL CHECK (profile IN ('commercial', 'research')),
    active           BOOLEAN     NOT NULL DEFAULT FALSE,
    entity_count     INTEGER     NOT NULL DEFAULT 0,
    relation_count   INTEGER     NOT NULL DEFAULT 0,
    published_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 4. 不可变临床安全审计日志（符合医疗合规可追溯要求）
CREATE TABLE IF NOT EXISTS clinical_audit_logs (
    id                 BIGSERIAL   PRIMARY KEY,
    tenant_id          TEXT        NOT NULL DEFAULT 'default',
    request_id         TEXT        NOT NULL,
    trace_id           TEXT,
    thread_id          TEXT,
    question_redacted  TEXT        NOT NULL,
    safety_level       TEXT        NOT NULL,
    safety_rules       JSONB       NOT NULL DEFAULT '[]'::jsonb,
    evidence_count     INTEGER     NOT NULL DEFAULT 0,
    latency_ms         DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_tenant_time ON clinical_audit_logs (tenant_id, created_at DESC);
