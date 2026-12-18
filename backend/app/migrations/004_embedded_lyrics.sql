-- Letras escritas dentro de los archivos de audio (opcional, desactivado por defecto).
-- Una fila por canción con el estado de la última escritura.
CREATE TABLE IF NOT EXISTS embedded_lyrics (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id       INTEGER NOT NULL UNIQUE REFERENCES tracks(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'pending',
    -- pending | written | needs_confirm | skipped | error | restored
    trigger        TEXT NOT NULL,            -- auto | manual | bulk | restore
    confirm_replace INTEGER NOT NULL DEFAULT 0, -- el administrador autorizó reemplazar una letra ajena
    restore        INTEGER NOT NULL DEFAULT 0,  -- pendiente de restaurar la letra anterior
    content_hash   TEXT,                     -- sha256 de la letra que escribió Orquestarr
    backup_file    TEXT,                     -- respaldo (JSON) de la letra que había antes
    message        TEXT,
    attempts       INTEGER NOT NULL DEFAULT 0,
    username       TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    written_at     TEXT
);
CREATE INDEX IF NOT EXISTS ix_embedded_status ON embedded_lyrics(status, id);
