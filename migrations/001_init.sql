-- Workshop schema. Nothing is ever deleted: rows are archived or closed, and every change is in history.
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE settings (
    key   text PRIMARY KEY,
    value jsonb NOT NULL
);

CREATE TABLE locations (
    id         serial PRIMARY KEY,
    code       text NOT NULL UNIQUE,          -- label code, e.g. W-S2-B05
    room       text NOT NULL DEFAULT '',
    shelf      text NOT NULL DEFAULT '',
    box        text NOT NULL DEFAULT '',
    note       text NOT NULL DEFAULT '',
    archived   boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE items (
    id              serial PRIMARY KEY,
    name            text NOT NULL,
    aliases         text[] NOT NULL DEFAULT '{}',     -- other names, including Latvian
    category        text NOT NULL DEFAULT 'other',
    kind            text NOT NULL DEFAULT 'part',     -- part | lot | tool | machine | supply
    part_number     text NOT NULL DEFAULT '',
    manufacturer    text NOT NULL DEFAULT '',
    specs           jsonb NOT NULL DEFAULT '{}',      -- key -> {value, source}
    capabilities    jsonb NOT NULL DEFAULT '{}',      -- tools/machines: key -> {value, source}
    contents        text NOT NULL DEFAULT '',         -- lots: what is inside
    condition       text NOT NULL DEFAULT 'good',     -- new | good | used | worn | needs_repair | broken
    location_id     integer REFERENCES locations(id),
    location_note   text NOT NULL DEFAULT '',         -- free text, e.g. "left side, top drawer"
    shop            text NOT NULL DEFAULT '',
    price           numeric(12,2),
    price_note      text NOT NULL DEFAULT '',         -- e.g. "per pack of 100"
    unit            text NOT NULL DEFAULT 'pcs',      -- pcs | m | g | ml
    quantity        numeric(14,3) NOT NULL DEFAULT 0, -- total on hand (best number)
    qty_low         numeric(14,3),                    -- range when estimated
    qty_high        numeric(14,3),
    qty_method      text NOT NULL DEFAULT 'told',     -- counted | label | weighed | estimated | told
    qty_date        date NOT NULL DEFAULT current_date,
    qty_note        text NOT NULL DEFAULT '',
    tare_grams      numeric(10,2),                    -- empty spool / container weight
    unit_weight_g   numeric(12,5),                    -- for counting by weight
    notes           text NOT NULL DEFAULT '',
    photo_missing   boolean NOT NULL DEFAULT false,
    archived        boolean NOT NULL DEFAULT false,
    archived_reason text NOT NULL DEFAULT '',
    search_text     text NOT NULL DEFAULT '',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX items_search_trgm ON items USING gin (search_text gin_trgm_ops);
CREATE INDEX items_category ON items (category) WHERE NOT archived;

CREATE TABLE projects (
    id          serial PRIMARY KEY,
    name        text NOT NULL,
    description text NOT NULL DEFAULT '',
    status      text NOT NULL DEFAULT 'planning',     -- planning | building | done | archived
    build_list  jsonb NOT NULL DEFAULT '[]',          -- last build-check request lines
    notes       text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Quantities that stay listed but are not free: reserved, built in, lent out, broken.
CREATE TABLE allocations (
    id         serial PRIMARY KEY,
    item_id    integer NOT NULL REFERENCES items(id),
    project_id integer REFERENCES projects(id),
    status     text NOT NULL,                         -- reserved | built_in | lent | broken | returned | consumed | cancelled
    quantity   numeric(14,3) NOT NULL CHECK (quantity > 0),
    note       text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    closed_at  timestamptz
);
CREATE INDEX allocations_item ON allocations (item_id) WHERE closed_at IS NULL;

CREATE TABLE photos (
    id          serial PRIMARY KEY,
    uid         text NOT NULL UNIQUE,                 -- file name stem, random
    path        text NOT NULL,                        -- relative to DATA_DIR/photos
    width       integer NOT NULL,
    height      integer NOT NULL,
    bytes       integer NOT NULL,
    sha256      text NOT NULL,
    taken_at    timestamptz,
    original_name text NOT NULL DEFAULT '',
    uploaded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX photos_sha ON photos (sha256);

CREATE TABLE item_photos (
    item_id   integer NOT NULL REFERENCES items(id),
    photo_id  integer NOT NULL REFERENCES photos(id),
    region    jsonb,                                  -- [x0,y0,x1,y1] in 0..1000 on that photo
    is_primary boolean NOT NULL DEFAULT false,
    added_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (item_id, photo_id)
);

-- Photo analysis jobs and the review list.
CREATE TABLE intake_jobs (
    id          serial PRIMARY KEY,
    photo_id    integer NOT NULL REFERENCES photos(id),
    status      text NOT NULL DEFAULT 'queued',       -- queued | analysing | ready | failed | paused_budget | done | discarded
    model       text NOT NULL DEFAULT '',
    attempts    integer NOT NULL DEFAULT 0,
    error       text NOT NULL DEFAULT '',
    note        text NOT NULL DEFAULT '',             -- what I typed when uploading
    result      jsonb,                                -- raw structured result from the model(s)
    cost_usd    numeric(10,5) NOT NULL DEFAULT 0,
    cost_eur    numeric(10,5) NOT NULL DEFAULT 0,
    seconds     numeric(8,2),
    created_at  timestamptz NOT NULL DEFAULT now(),
    analysed_at timestamptz,
    reviewed_at timestamptz
);
CREATE INDEX intake_jobs_status ON intake_jobs (status);

CREATE TABLE intake_candidates (
    id            serial PRIMARY KEY,
    job_id        integer NOT NULL REFERENCES intake_jobs(id),
    position      integer NOT NULL DEFAULT 0,
    data          jsonb NOT NULL,                     -- editable proposal
    matches       jsonb NOT NULL DEFAULT '[]',        -- possible existing items
    decision      text NOT NULL DEFAULT 'pending',    -- pending | accepted | rejected | merged
    mode          text NOT NULL DEFAULT '',           -- new_item | add_stock | recount
    target_item_id integer REFERENCES items(id),
    result_item_id integer REFERENCES items(id),
    decided_at    timestamptz
);
CREATE INDEX intake_candidates_job ON intake_candidates (job_id);

CREATE TABLE ai_usage (
    id         serial PRIMARY KEY,
    at         timestamptz NOT NULL DEFAULT now(),
    job_id     integer REFERENCES intake_jobs(id),
    purpose    text NOT NULL,                         -- analyse | second_look | test
    model      text NOT NULL,
    input_tokens  integer NOT NULL DEFAULT 0,
    output_tokens integer NOT NULL DEFAULT 0,
    cost_usd   numeric(10,5) NOT NULL DEFAULT 0,
    cost_eur   numeric(10,5) NOT NULL DEFAULT 0
);
CREATE INDEX ai_usage_at ON ai_usage (at);

-- Every change: who, when, what (before/after snapshots of the changed fields).
CREATE TABLE history (
    id          bigserial PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT now(),
    actor       text NOT NULL,                        -- me | photo | ai:<client name>
    entity      text NOT NULL,                        -- item | allocation | project | location
    entity_id   integer NOT NULL,
    item_id     integer,                              -- the item this change concerns, for item pages
    action      text NOT NULL,
    summary     text NOT NULL DEFAULT '',
    before      jsonb,
    after       jsonb,
    undone_by   bigint REFERENCES history(id),
    undo_of     bigint REFERENCES history(id)
);
CREATE INDEX history_item ON history (item_id, at DESC);
CREATE INDEX history_at ON history (at DESC);

-- Sign-in
CREATE TABLE web_sessions (
    id         text PRIMARY KEY,                      -- random, stored in the signed cookie
    created_at timestamptz NOT NULL DEFAULT now(),
    last_seen  timestamptz NOT NULL DEFAULT now(),
    user_agent text NOT NULL DEFAULT '',
    revoked_at timestamptz
);

CREATE TABLE login_attempts (
    id   bigserial PRIMARY KEY,
    at   timestamptz NOT NULL DEFAULT now(),
    ip   text NOT NULL,
    ok   boolean NOT NULL
);

CREATE TABLE api_keys (
    id           serial PRIMARY KEY,
    name         text NOT NULL,
    prefix       text NOT NULL,                       -- first characters, shown in the list
    token_hash   text NOT NULL UNIQUE,                -- sha256 of the full key
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at   timestamptz
);

CREATE TABLE oauth_clients (
    client_id   text PRIMARY KEY,
    info        jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    revoked_at  timestamptz
);

CREATE TABLE oauth_requests (                         -- authorize requests waiting for login + consent
    id          text PRIMARY KEY,
    client_id   text NOT NULL REFERENCES oauth_clients(client_id),
    params      jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    used_at     timestamptz
);

CREATE TABLE oauth_codes (
    code_hash   text PRIMARY KEY,
    client_id   text NOT NULL REFERENCES oauth_clients(client_id),
    data        jsonb NOT NULL,
    expires_at  timestamptz NOT NULL,
    used_at     timestamptz
);

CREATE TABLE oauth_tokens (
    token_hash  text PRIMARY KEY,
    kind        text NOT NULL,                        -- access | refresh
    client_id   text NOT NULL REFERENCES oauth_clients(client_id),
    scopes      text[] NOT NULL,
    resource    text,
    grant_id    text NOT NULL,                        -- one consent = one grant; revoking it ends all its tokens
    expires_at  timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at  timestamptz
);
CREATE INDEX oauth_tokens_grant ON oauth_tokens (grant_id);
