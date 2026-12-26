-- Voice notes recorded alongside photo uploads (stored as compact MP3 under DATA_DIR/photos/voice/).
CREATE TABLE voice_notes (
    id          serial PRIMARY KEY,
    uid         text NOT NULL UNIQUE,
    path        text NOT NULL,                  -- relative to DATA_DIR/photos, e.g. voice/2026/12/<uid>.mp3
    bytes       integer NOT NULL,
    duration_s  numeric(6,1),
    transcript  text NOT NULL DEFAULT '',
    model       text NOT NULL DEFAULT '',
    cost_eur    numeric(10,5) NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE intake_jobs ADD COLUMN voice_note_id integer REFERENCES voice_notes(id);
