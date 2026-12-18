# Backup and restore

*Español: [../respaldo-restauracion.md](../respaldo-restauracion.md)*

## What `/data` (`APP_DATA_PATH`) contains

| Folder | Contents | Back up? |
|---|---|---|
| `database/` | `orquestarr.db` (SQLite in WAL mode): library, queue, history, users, settings | **Yes** (with a consistent backup, not by copying the live file) |
| `config/` | `internal.token` (backend↔worker secret), `setup.token` | Yes |
| `backups/` | Automatic database backups; `lrc/` keeps `.lrc` files replaced with your approval; `embedded/` keeps embedded lyrics that were replaced | Yes |
| `models/` | AI models (~1.3 GB) | No; they are downloaded again |
| `temp/` | Job temporary files; cleaned automatically | No |
| `logs/` | Logs | Optional |

The `.lrc` files live next to the music and are covered by your normal library backup.

## Automatic backups

The backend makes a periodic backup (every `backup_interval_hours`, daily by default) with SQLite's `backup` API, which is safe even while writes are happening. They are saved as `/data/backups/orquestarr-YYYYMMDD-HHMMSS.db`. Frequency and retention (`backup_keep`) are set in **Settings → System**; the backups are listed there too, and you can create one on the spot.

## Manual backup

```bash
docker compose exec orquestarr python -m app.cli backup
```

Full bundle (consistent database + configuration + replaced `.lrc` files) as a `.tar.gz`:
```bash
sh scripts/backup.sh /path/to/backups/orquestarr
```

## Restore

1. Stop the services:
   ```bash
   docker compose stop
   ```
2. If you start from a `.tar.gz`, extract it into `APP_DATA_PATH`; this brings back `config/` and `backups/`.
3. Restore the database:
   ```bash
   docker compose run --rm --no-deps orquestarr python -m app.cli restore /data/backups/orquestarr-YYYYMMDD-HHMMSS.db
   ```
   The command checks the backup with `PRAGMA integrity_check`. Before replacing it, it copies the current database to `database/orquestarr-before-restore-*.db`.
4. Start again:
   ```bash
   docker compose up -d
   ```
   Jobs that were "processing" in the backup go back to the queue. The incremental scan reconciles library changes made after the backup.

## Recovering a replaced `.lrc`

When you approve overwriting an existing `.lrc` (from Review), the original is first copied to:

```
/data/backups/lrc/<date>/<relative path of the file>.lrc
```

To recover it, copy that file back to its folder.

## Recovering replaced embedded lyrics

If you turned on *Also write the lyrics into the audio file* and confirmed replacing lyrics the file already had, those lyrics are first saved to:

```
/data/backups/embedded/<date>/<id>-<time>-<suffix>.json
```

The simplest way back is **Restore the previous lyrics** in the track details (Library). If there was nothing to back up, the button is **Remove from the file**. The JSON holds the path, the tag and the original text, in case you need to recover it by hand. Only the lyrics tags are backed up, not the whole audio file.
