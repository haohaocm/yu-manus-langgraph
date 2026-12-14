-- VEC-DB V1：manus_vec 库内 DDL（在目标库执行，勿在 yu_ai_agent / rwdb 执行）
-- 用法备忘：先 CREATE DATABASE manus_vec；再 psql/psycopg2 连 manus_vec 跑本文件。

CREATE EXTENSION IF NOT EXISTS vector;

-- 一行 ≈ 本仓 TextChunk + embedding；workspace_id 隔离多工程
CREATE TABLE IF NOT EXISTS code_chunks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chunk_id        TEXT NOT NULL,
    workspace_id    TEXT NOT NULL,
    path            TEXT NOT NULL,
    start_line      INTEGER NOT NULL CHECK (start_line >= 1),
    end_line        INTEGER NOT NULL CHECK (end_line >= start_line),
    content         TEXT NOT NULL,
    embedding       vector(1024) NOT NULL,
    strategy        TEXT,
    content_hash    TEXT,
    mtime           TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT code_chunks_workspace_chunk UNIQUE (workspace_id, chunk_id)
);

COMMENT ON TABLE code_chunks IS 'yu-manus-langgraph code/doc chunks for semantic search (VEC-DB)';
COMMENT ON COLUMN code_chunks.chunk_id IS 'Same as TextChunk.chunk_id, e.g. path:start-end';
COMMENT ON COLUMN code_chunks.workspace_id IS 'Logical workspace key (path hash or configured id)';
COMMENT ON COLUMN code_chunks.strategy IS 'Optional chunk strategy id: line|python_ast|markdown_header';

CREATE INDEX IF NOT EXISTS code_chunks_embedding_hnsw
    ON code_chunks
    USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS code_chunks_workspace_path
    ON code_chunks (workspace_id, path);
