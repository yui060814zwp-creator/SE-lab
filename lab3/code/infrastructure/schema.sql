-- 校园食刻 数据库结构（SQLite）
-- 设计原则：
--   1. 金额一律以"分"存整数；时间一律存 UTC ISO 字符串，展示时转 +08:00；
--   2. 订单状态只能由 order_ledger 追加流水的方式变更，流水只追加；
--   3. 操作日志与业务同库同事务（REQ-019、REQ-022）；
--   4. 高频查询列建索引，满足 REQ-016 的单次查询与分页要求。

CREATE TABLE IF NOT EXISTS accounts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    phone           TEXT    NOT NULL UNIQUE,
    name            TEXT    NOT NULL,
    role            TEXT    NOT NULL,
    salt            TEXT    NOT NULL,
    password_hash   TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'active',
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until    TEXT,
    token_version   INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    account_id  INTEGER NOT NULL REFERENCES accounts(id),
    expires_at  TEXT    NOT NULL,
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_account ON sessions(account_id);

CREATE TABLE IF NOT EXISTS shops (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    merchant_id   INTEGER NOT NULL REFERENCES accounts(id),
    name          TEXT    NOT NULL,
    address       TEXT    NOT NULL,
    phone         TEXT    NOT NULL,
    open_time     TEXT    NOT NULL DEFAULT '09:00',
    close_time    TEXT    NOT NULL DEFAULT '21:00',
    status        TEXT    NOT NULL DEFAULT 'open',
    radius_km     REAL    NOT NULL DEFAULT 3.0,
    lat           REAL    NOT NULL,
    lng           REAL    NOT NULL,
    forced_open   INTEGER NOT NULL DEFAULT 0,
    review_status TEXT    NOT NULL DEFAULT 'approved',
    created_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shops_merchant ON shops(merchant_id);

CREATE TABLE IF NOT EXISTS categories (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id INTEGER NOT NULL REFERENCES shops(id),
    name    TEXT    NOT NULL,
    sort    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS dishes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id     INTEGER NOT NULL REFERENCES shops(id),
    category_id INTEGER NOT NULL REFERENCES categories(id),
    name        TEXT    NOT NULL,
    intro       TEXT    NOT NULL DEFAULT '',
    image       TEXT    NOT NULL DEFAULT '',
    listed      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dishes_shop ON dishes(shop_id, listed);

CREATE TABLE IF NOT EXISTS specs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    dish_id     INTEGER NOT NULL REFERENCES dishes(id),
    name        TEXT    NOT NULL,
    price_cents INTEGER NOT NULL,
    stock       INTEGER NOT NULL DEFAULT 0,
    sold_out    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_specs_dish ON specs(dish_id);

CREATE TABLE IF NOT EXISTS cart_items (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id        INTEGER NOT NULL REFERENCES accounts(id),
    shop_id            INTEGER NOT NULL REFERENCES shops(id),
    dish_id            INTEGER NOT NULL REFERENCES dishes(id),
    spec_id            INTEGER NOT NULL REFERENCES specs(id),
    qty                INTEGER NOT NULL,
    price_cents_at_add INTEGER NOT NULL,
    created_at         TEXT    NOT NULL,
    UNIQUE (customer_id, spec_id)
);
CREATE INDEX IF NOT EXISTS idx_cart_customer ON cart_items(customer_id);

CREATE TABLE IF NOT EXISTS addresses (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES accounts(id),
    contact     TEXT    NOT NULL,
    phone       TEXT    NOT NULL,
    detail      TEXT    NOT NULL,
    is_default  INTEGER NOT NULL DEFAULT 0,
    lat         REAL    NOT NULL,
    lng         REAL    NOT NULL,
    distance_km REAL    NOT NULL,
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_addresses_customer ON addresses(customer_id);

CREATE TABLE IF NOT EXISTS orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no        TEXT    NOT NULL UNIQUE,
    customer_id     INTEGER NOT NULL REFERENCES accounts(id),
    shop_id         INTEGER NOT NULL REFERENCES shops(id),
    status          TEXT    NOT NULL,
    total_cents     INTEGER NOT NULL,
    delivery_fee_cents INTEGER NOT NULL DEFAULT 0,
    delivery_type   TEXT    NOT NULL DEFAULT 'delivery',
    remark          TEXT    NOT NULL DEFAULT '',
    address_snapshot TEXT   NOT NULL DEFAULT '',
    contact_snapshot TEXT   NOT NULL DEFAULT '',
    phone_snapshot  TEXT    NOT NULL DEFAULT '',
    idempotency_key TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL,
    paid_at         TEXT,
    accepted_at     TEXT,
    served_at       TEXT,
    delivered_at    TEXT,
    cancelled_at    TEXT,
    cancel_reason   TEXT,
    cancel_by       TEXT,
    refund_done_at  TEXT,
    voided          INTEGER NOT NULL DEFAULT 0,
    void_reason     TEXT,
    accept_reminded_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_shop ON orders(shop_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_idem ON orders(customer_id, idempotency_key);

CREATE TABLE IF NOT EXISTS order_items (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id         INTEGER NOT NULL REFERENCES orders(id),
    dish_id          INTEGER NOT NULL,
    spec_id          INTEGER NOT NULL,
    dish_name        TEXT    NOT NULL,
    spec_name        TEXT    NOT NULL,
    unit_price_cents INTEGER NOT NULL,
    qty              INTEGER NOT NULL,
    amount_cents     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_order_items_dish ON order_items(dish_id);

CREATE TABLE IF NOT EXISTS payments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        INTEGER NOT NULL REFERENCES orders(id),
    channel         TEXT    NOT NULL,
    channel_txn_no  TEXT    NOT NULL,
    amount_cents    INTEGER NOT NULL,
    status          TEXT    NOT NULL,
    created_at      TEXT    NOT NULL,
    paid_at         TEXT,
    UNIQUE (channel, channel_txn_no)
);
CREATE INDEX IF NOT EXISTS idx_payments_order ON payments(order_id);

CREATE TABLE IF NOT EXISTS refunds (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL REFERENCES orders(id),
    payment_id  INTEGER NOT NULL REFERENCES payments(id),
    refund_no   TEXT    NOT NULL UNIQUE,
    amount_cents INTEGER NOT NULL,
    status      TEXT    NOT NULL,
    reason      TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL,
    done_at     TEXT,
    fail_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_refunds_order ON refunds(order_id);

CREATE TABLE IF NOT EXISTS deliveries (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    delivery_no   TEXT    NOT NULL UNIQUE,
    rider_id      INTEGER REFERENCES accounts(id),
    status        TEXT    NOT NULL,
    pick_code     TEXT    NOT NULL,
    created_at    TEXT    NOT NULL,
    assigned_at   TEXT,
    picked_at     TEXT,
    delivered_at  TEXT,
    fail_reason   TEXT,
    overdue_notified_at TEXT,
    void_reason   TEXT
);
CREATE INDEX IF NOT EXISTS idx_deliveries_rider ON deliveries(rider_id, status);
CREATE INDEX IF NOT EXISTS idx_deliveries_status ON deliveries(status, created_at);

CREATE TABLE IF NOT EXISTS order_ledger (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL REFERENCES orders(id),
    from_status TEXT    NOT NULL,
    to_status   TEXT    NOT NULL,
    event       TEXT    NOT NULL,
    actor_id    INTEGER NOT NULL,
    actor_role  TEXT    NOT NULL,
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledger_order ON order_ledger(order_id, id);

CREATE TABLE IF NOT EXISTS operation_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id    INTEGER NOT NULL,
    actor_role  TEXT    NOT NULL,
    log_type    TEXT    NOT NULL,
    target_type TEXT    NOT NULL,
    target_no   TEXT    NOT NULL,
    before_json TEXT    NOT NULL DEFAULT '{}',
    after_json  TEXT    NOT NULL DEFAULT '{}',
    ip          TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_created ON operation_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_logs_target ON operation_logs(target_no, id);
CREATE INDEX IF NOT EXISTS idx_logs_actor ON operation_logs(actor_id, id);

CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES accounts(id),
    order_no   TEXT    NOT NULL DEFAULT '',
    title      TEXT    NOT NULL,
    body       TEXT    NOT NULL,
    created_at TEXT    NOT NULL,
    read_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, id DESC);

CREATE TABLE IF NOT EXISTS idempotency (
    key        TEXT    NOT NULL,
    scope      TEXT    NOT NULL,
    state      TEXT    NOT NULL DEFAULT 'in_progress',
    payload    TEXT    NOT NULL DEFAULT '',
    created_at TEXT    NOT NULL,
    PRIMARY KEY (key, scope)
);
