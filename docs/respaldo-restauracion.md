# Respaldo y restauración

## Qué contiene `/data` (`APP_DATA_PATH`)

| Carpeta | Contenido | ¿Respaldar? |
|---|---|---|
| `database/` | `orquestarr.db` (SQLite en modo WAL): biblioteca, cola, historial, usuarios, ajustes | **Sí** (mediante respaldo consistente, no copiando el archivo en caliente) |
| `config/` | `internal.token` (secreto backend↔worker), `setup.token` | Sí |
| `backups/` | Respaldos automáticos de la BD; `lrc/` guarda los `.lrc` reemplazados con autorización | Sí |
| `models/` | Modelos de IA (~1,3 GB) | No; se vuelven a descargar |
| `temp/` | Temporales de trabajos; se vacía sola | No |
| `logs/` | Registros | Opcional |

Los archivos `.lrc` viven junto a la música y entran en el respaldo normal de su biblioteca.

## Respaldos automáticos

El backend crea un respaldo periódico (cada `backup_interval_hours`, por defecto diario) con la API `backup` de SQLite, que es segura aunque haya escrituras en curso. Los guarda en `/data/backups/orquestarr-AAAAMMDD-HHMMSS.db`. La frecuencia y la retención (`backup_keep`) se configuran en **Ajustes → Mantenimiento y sesión**; ahí mismo se listan los respaldos y se puede crear uno al instante.

## Respaldo manual

```bash
docker compose exec orquestarr python -m app.cli backup
```

Paquete completo (BD consistente + configuración + `.lrc` reemplazados) en un `.tar.gz`:
```bash
sh scripts/backup.sh /ruta/a/respaldos/orquestarr
```

## Restauración

1. Detenga los servicios:
   ```bash
   docker compose stop
   ```
2. Si viene de un `.tar.gz`, extráigalo en `APP_DATA_PATH`; recupera `config/` y `backups/`.
3. Restaure la base de datos:
   ```bash
   docker compose run --rm --no-deps orquestarr python -m app.cli restore /data/backups/orquestarr-AAAAMMDD-HHMMSS.db
   ```
   El comando verifica el respaldo con `PRAGMA integrity_check`. Antes de reemplazarla, copia la base actual a `database/orquestarr-before-restore-*.db`.
4. Arranque:
   ```bash
   docker compose up -d
   ```
   Los trabajos que estaban "en proceso" en el respaldo vuelven a la cola. El escaneo incremental reconcilia los cambios de la biblioteca ocurridos después del respaldo.

## Recuperar un `.lrc` reemplazado

Cuando usted autoriza sobrescribir un `.lrc` existente (desde Revisión), el original se copia antes a:

```
/data/backups/lrc/<fecha>/<ruta relativa del archivo>.lrc
```

Para recuperarlo, copie ese archivo de vuelta a su carpeta.
