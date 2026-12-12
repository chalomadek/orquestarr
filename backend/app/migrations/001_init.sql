-- Orquestarr: esquema inicial
CREATE TABLE IF NOT EXISTS tracks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    path            TEXT NOT NULL UNIQUE,          -- relativa a /music, siempre con '/'
    artist          TEXT,
    title           TEXT,
    album           TEXT,
    album_artist    TEXT,
    duration        REAL,                          -- segundos
    format          TEXT,                          -- extensión en minúsculas
    size            INTEGER NOT NULL,
    mtime           REAL NOT NULL,
    content_hash    TEXT,                          -- sha256 parcial (inicio+fin+tamaño)
    has_external_lrc INTEGER NOT NULL DEFAULT 0,
    has_embedded_synced INTEGER NOT NULL DEFAULT 0,
    has_embedded_plain  INTEGER NOT NULL DEFAULT 0,
    lyrics_state    TEXT NOT NULL DEFAULT 'unchecked',
    -- unchecked | synced | plain | none | instrumental | review | conflict | error | processing
    lyrics_source   TEXT,
    missing         INTEGER NOT NULL DEFAULT 0,
    missing_since   TEXT,
    metadata_error  TEXT,
    first_seen_at   TEXT NOT NULL,
    last_scanned_at TEXT NOT NULL,
    last_checked_at TEXT,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tracks_state ON tracks(lyrics_state);
CREATE INDEX IF NOT EXISTS ix_tracks_hash ON tracks(content_hash);
CREATE INDEX IF NOT EXISTS ix_tracks_missing ON tracks(missing);
CREATE INDEX IF NOT EXISTS ix_tracks_artist ON tracks(artist COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_tracks_title ON tracks(title COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_tracks_format ON tracks(format);

CREATE TABLE IF NOT EXISTS lyrics (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id      INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    source        TEXT NOT NULL,
    -- external_lrc | embedded_synced | embedded_plain | lrclib_synced | lrclib_plain |
    -- aligned | transcribed | manual
    kind          TEXT NOT NULL CHECK (kind IN ('synced', 'plain', 'enhanced')),
    format        TEXT NOT NULL DEFAULT 'lrc',
    content       TEXT NOT NULL,
    language      TEXT,
    quality_score REAL,
    status        TEXT NOT NULL,
    -- found | candidate | written | review | conflict | rejected | invalid | superseded
    file_path     TEXT,                    -- ruta relativa del .lrc escrito/leído
    line_count    INTEGER,
    first_ts      REAL,
    last_ts       REAL,
    job_id        INTEGER,
    details       TEXT,                    -- JSON
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_lyrics_track ON lyrics(track_id);
CREATE INDEX IF NOT EXISTS ix_lyrics_status ON lyrics(status);

CREATE TABLE IF NOT EXISTS jobs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id         INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    type             TEXT NOT NULL CHECK (type IN ('lookup', 'align', 'transcribe')),
    status           TEXT NOT NULL DEFAULT 'pending',
    -- pending | searching | separating | transcribing | aligning | completed | review | error | cancelled
    stage            TEXT,
    progress         REAL,                 -- 0..1 o NULL si no se conoce
    progress_detail  TEXT,
    priority         INTEGER NOT NULL DEFAULT 0,
    attempts         INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL DEFAULT 3,
    error            TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    worker_id        TEXT,
    payload          TEXT,                 -- JSON
    result           TEXT,                 -- JSON resumen
    metrics          TEXT,                 -- JSON (tiempos, memoria)
    not_before       TEXT,                 -- pospuesto hasta
    heartbeat_at     TEXT,
    created_at       TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status, type, priority, id);
CREATE INDEX IF NOT EXISTS ix_jobs_track ON jobs(track_id);
-- Un único trabajo activo por canción: evita duplicados a nivel de base de datos.
CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_active_track ON jobs(track_id)
    WHERE status IN ('pending', 'searching', 'separating', 'transcribing', 'aligning');

CREATE TABLE IF NOT EXISTS processing_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id   INTEGER REFERENCES tracks(id) ON DELETE SET NULL,
    job_id     INTEGER,
    category   TEXT NOT NULL,   -- scan | lookup | ai | write | conflict | error | manual | auth | system
    event      TEXT NOT NULL,
    message    TEXT,
    details    TEXT,            -- JSON
    username   TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_history_track ON processing_history(track_id);
CREATE INDEX IF NOT EXISTS ix_history_cat ON processing_history(category, id);

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,    -- JSON
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scan_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger     TEXT NOT NULL,   -- scheduled | manual | startup
    status      TEXT NOT NULL,   -- running | completed | error | interrupted
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    files_seen  INTEGER NOT NULL DEFAULT 0,
    new_count   INTEGER NOT NULL DEFAULT 0,
    modified_count INTEGER NOT NULL DEFAULT 0,
    moved_count INTEGER NOT NULL DEFAULT 0,
    missing_count INTEGER NOT NULL DEFAULT 0,
    unchanged_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    error       TEXT
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    last_login_at TEXT,
    password_changed_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    id_hash     TEXT PRIMARY KEY,           -- sha256 del token; el token nunca se guarda
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    ip          TEXT,
    user_agent  TEXT
);
CREATE INDEX IF NOT EXISTS ix_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS auth_failures (
    key          TEXT PRIMARY KEY,           -- 'ip:1.2.3.4' o 'user:nombre'
    failures     INTEGER NOT NULL,
    window_start TEXT NOT NULL,
    locked_until TEXT
);
