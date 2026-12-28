-- PostgreSQL 业务增量。先暂停接单并等待在途任务结束，备份业务库、媒体和图检查点。
-- 只新增字段，不重写历史内容。历史稿件与媒体缺可信来源标识，默认不准投向生产。
BEGIN;
SET LOCAL lock_timeout = '10s';
ALTER TABLE studio_articles
    ADD COLUMN IF NOT EXISTS product_name VARCHAR NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS product_details TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS image_brief TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS purpose VARCHAR NOT NULL DEFAULT 'guide',
    ADD COLUMN IF NOT EXISTS demo BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS from_version INTEGER,
    ADD COLUMN IF NOT EXISTS from_node VARCHAR NOT NULL DEFAULT '';
ALTER TABLE studio_drafts
    ADD COLUMN IF NOT EXISTS from_version INTEGER,
    ADD COLUMN IF NOT EXISTS from_node VARCHAR NOT NULL DEFAULT '';
ALTER TABLE studio_illustrations
    ADD COLUMN IF NOT EXISTS origin VARCHAR NOT NULL DEFAULT 'legacy',
    ADD COLUMN IF NOT EXISTS adopted_by VARCHAR NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS adopted_at VARCHAR NOT NULL DEFAULT '';
ALTER TABLE studio_calls
    ADD COLUMN IF NOT EXISTS settlement_reference VARCHAR NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS acknowledged_by VARCHAR NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS acknowledged_at VARCHAR NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS settled_by VARCHAR NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS settled_at VARCHAR NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS original_cents INTEGER,
    ADD COLUMN IF NOT EXISTS first_token_ms INTEGER,
    ADD COLUMN IF NOT EXISTS routing_reason VARCHAR NOT NULL DEFAULT '';
ALTER TABLE studio_events ADD COLUMN IF NOT EXISTS source VARCHAR NOT NULL DEFAULT 'snapshot';
COMMIT;
-- 回退时先停写，等待新模式任务结清并导出新凭证，保持新增列及其默认值，回到旧版应用即可读取旧列。
-- 旧版未识别来源，禁用旧应用的生产送审、生成和核账入口。需要完全还原时从升级前一致性快照恢复到新库，
-- 核对切换期间新稿与账本后再切流，禁止直接删列或覆盖增量数据。
