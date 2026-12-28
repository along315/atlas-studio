-- PostgreSQL 17 首次部署基线，需在独立空库执行。重复执行会回滚，禁止覆盖已有表。

BEGIN;

CREATE TABLE atlas_accounts (
    id VARCHAR(64) NOT NULL,
    username VARCHAR(100) NOT NULL,
    name VARCHAR(120) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    role VARCHAR(24) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    enabled BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (username)
);

CREATE TABLE atlas_audit (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    action VARCHAR(160) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    detail JSON NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_atlas_audit_shop_id ON atlas_audit (shop_id);

CREATE TABLE atlas_login_rate (
    key VARCHAR(64) NOT NULL,
    hits INTEGER NOT NULL,
    until BIGINT NOT NULL,
    PRIMARY KEY (key)
);

CREATE INDEX ix_atlas_login_rate_until ON atlas_login_rate (until);

CREATE TABLE studio_articles (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    author VARCHAR NOT NULL,
    author_name VARCHAR NOT NULL,
    request_id VARCHAR NOT NULL,
    fingerprint VARCHAR NOT NULL,
    brief TEXT NOT NULL,
    product_id VARCHAR NOT NULL,
    product_name VARCHAR NOT NULL,
    product_details TEXT NOT NULL,
    image_brief TEXT NOT NULL,
    purpose VARCHAR NOT NULL,
    demo BOOLEAN NOT NULL,
    tone VARCHAR NOT NULL,
    image_count INTEGER NOT NULL,
    complexity VARCHAR NOT NULL,
    model_mode VARCHAR NOT NULL,
    image_mode VARCHAR NOT NULL,
    simulate_failure BOOLEAN NOT NULL,
    version INTEGER NOT NULL,
    cycle INTEGER NOT NULL,
    status VARCHAR NOT NULL,
    node VARCHAR NOT NULL,
    topic VARCHAR NOT NULL,
    title VARCHAR NOT NULL,
    body TEXT NOT NULL,
    from_version INTEGER,
    from_node VARCHAR NOT NULL,
    instruction VARCHAR NOT NULL,
    error VARCHAR NOT NULL,
    lease VARCHAR NOT NULL,
    lease_until DOUBLE PRECISION NOT NULL,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, request_id)
);

CREATE INDEX ix_studio_queue ON studio_articles (status, lease_until, created_at);

CREATE INDEX ix_studio_recent ON studio_articles (shop_id, created_at);

CREATE TABLE studio_drafts (
    shop_id VARCHAR NOT NULL,
    article_id VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    title VARCHAR NOT NULL,
    topic VARCHAR NOT NULL,
    body TEXT NOT NULL,
    from_version INTEGER,
    from_node VARCHAR NOT NULL,
    instruction VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (shop_id, article_id, version)
);

CREATE TABLE studio_illustrations (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    article_id VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    position INTEGER NOT NULL,
    caption VARCHAR NOT NULL,
    png BYTEA NOT NULL,
    asset_id VARCHAR,
    origin VARCHAR NOT NULL,
    adopted_by VARCHAR NOT NULL,
    adopted_at VARCHAR NOT NULL,
    maintainer VARCHAR NOT NULL,
    sending VARCHAR NOT NULL,
    send_until DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, article_id, version, position)
);

CREATE TABLE studio_calls (
    request_id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    article_id VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    node VARCHAR NOT NULL,
    position INTEGER NOT NULL,
    attempt INTEGER NOT NULL,
    model VARCHAR NOT NULL,
    mode VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    elapsed_ms INTEGER NOT NULL,
    cost_cents INTEGER,
    billing VARCHAR NOT NULL,
    pricing_version VARCHAR NOT NULL,
    provider_id VARCHAR NOT NULL,
    settlement_reference VARCHAR NOT NULL,
    acknowledged_by VARCHAR NOT NULL,
    acknowledged_at VARCHAR NOT NULL,
    settled_by VARCHAR NOT NULL,
    settled_at VARCHAR NOT NULL,
    original_cents INTEGER,
    first_token_ms INTEGER,
    routing_reason VARCHAR NOT NULL,
    error VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (request_id)
);

CREATE INDEX ix_studio_call ON studio_calls (shop_id, article_id, version, node, position);

CREATE TABLE studio_events (
    seq SERIAL NOT NULL,
    shop_id VARCHAR NOT NULL,
    article_id VARCHAR NOT NULL,
    cycle INTEGER NOT NULL,
    version INTEGER NOT NULL,
    type VARCHAR NOT NULL,
    node VARCHAR NOT NULL,
    message TEXT NOT NULL,
    source VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (seq)
);

CREATE INDEX ix_studio_stream ON studio_events (shop_id, article_id, seq);

CREATE TABLE studio_budget (
    shop_id VARCHAR NOT NULL,
    "window" INTEGER NOT NULL,
    used INTEGER NOT NULL,
    PRIMARY KEY (shop_id)
);

CREATE TABLE atlas_sessions (
    digest VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    expires BIGINT NOT NULL,
    PRIMARY KEY (digest),
    FOREIGN KEY(user_id) REFERENCES atlas_accounts (id) ON DELETE CASCADE
);

CREATE INDEX ix_atlas_sessions_user_id ON atlas_sessions (user_id);

CREATE INDEX ix_atlas_sessions_expires ON atlas_sessions (expires);

COMMIT;
