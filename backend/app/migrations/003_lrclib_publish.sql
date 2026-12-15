-- Publicaciones en LRCLIB de letras generadas por Orquestarr (opcional, desactivado por defecto).
CREATE TABLE IF NOT EXISTS lrclib_publications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id     INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    lyrics_id    INTEGER NOT NULL UNIQUE REFERENCES lyrics(id) ON DELETE CASCADE,
    status       TEXT NOT NULL DEFAULT 'pending',
    -- pending | publishing | published | skipped | error
    trigger      TEXT NOT NULL,            -- auto | manual | bulk
    message      TEXT,
    attempts     INTEGER NOT NULL DEFAULT 0,
    not_before   TEXT,
    username     TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    published_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_lrclib_pub_status ON lrclib_publications(status, id);
CREATE INDEX IF NOT EXISTS ix_lrclib_pub_track ON lrclib_publications(track_id);
