-- 0.5: canciones omitidas (instrumentales u otras) que no se vuelven a buscar ni transcribir.
ALTER TABLE tracks ADD COLUMN skipped INTEGER NOT NULL DEFAULT 0;
-- Las marcadas a mano como instrumentales en versiones anteriores pasan a omitidas.
UPDATE tracks SET skipped=1 WHERE lyrics_state='instrumental' AND lyrics_source='manual';
