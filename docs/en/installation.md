# Installing and updating over SSH (CLI)

*Español: [../instalacion.md](../instalacion.md)*

> With a stack manager (Portainer, Dockhand…) the process is the same: paste `docker-compose.yml` as a stack and the contents of `.env.example`, with your values, as variables. This guide does it over SSH with `docker compose`.

## Requirements

- Linux x86_64 NAS or server with Docker Engine 24 or later and Docker Compose v2.
- Free space:
  - ~4 GB for the images (on the Docker disk);
  - ~2–3 GB in `APP_DATA_PATH`, for the AI models (~1.3 GB) and the database.
- Internet access: for LRCLIB and to download the models the first time the AI is used.
- If the GHCR images are private (for example in your own fork), a *classic* token with `read:packages`.

## Step-by-step installation

You only need two files from the repository: `docker-compose.yml` and `.env.example`.

1. Create the folders. The data folder must belong to the user the containers will run as:
   ```bash
   id your_user                                   # uid = PUID, gid = PGID
   sudo mkdir -p /path/to/orquestarr/data
   sudo chown 1000:1000 /path/to/orquestarr/data   # use the uid:gid from above
   ```
   Optional: `sudo sh scripts/init.sh` does the same and also checks the paths, if you have the repository on the NAS.
2. Copy the files to a stack folder, for example `/path/to/orquestarr`:
   - `docker-compose.yml`
   - `.env.example`, saved as **`.env`**
3. Edit `.env`:
   - `MUSIC_PATH`: the real path of the music library.
   - `APP_DATA_PATH`: the data folder from step 1.
   - `PUID` and `PGID`: the user that owns the music. It needs to read the music, create `.lrc` files in its folders and write to `APP_DATA_PATH`.
   - `ORQUESTARR_VERSION`: the released version you want to use.
4. Only if the images are private: log in to GHCR once, with your GitHub user and the token:
   ```bash
   docker login ghcr.io
   ```
5. Start it:
   ```bash
   cd /path/to/orquestarr
   docker compose up -d
   ```
6. Get the initial setup token:
   ```bash
   docker compose logs orquestarr | grep -i "token"
   ```
   It is also in `APP_DATA_PATH/config/setup.token` (permissions 0600).
7. Open `http://NAS_IP:8080` and create the administrator account with that token. The token stops working once used. There is no default password.
8. In **Settings**, check the scan interval and the thresholds. Then start the first scan from the **Dashboard**.

To check the status:
```bash
docker compose ps
```
Both services should show as `healthy`. The worker does not publish any port.

## Telling Orquestarr when Lidarr imports music (optional)

Without this, new music is picked up by the next scheduled scan. With the notice, Orquestarr checks only the imported album's folder a few seconds later.

1. In **Settings → Integrations**, turn on *Receive import notices (Lidarr or other tools)* and save. Copy the URL and key shown in that card.
2. In Lidarr: **Settings → Connect → + → Webhook**.
   - Triggers: *On Release Import*, *On Upgrade*, *On Rename* and *On Track Retag* (and, if you like, *On Album Delete* and *On Artist Delete*).
   - URL: the one you copied, for example `http://NAS_IP:8080/api/hooks/import`.
   - Method: `POST`.
   - Username: anything. Password: the key.
3. Press **Test**. **History** should show "Test notice received from…".

If Lidarr sees the music under a different path than Orquestarr (for example `/data/music` instead of `/music`), enter that path in *Library path in the other application*. Other tools can send `{"path": "/album/path"}` or `{"paths": [...]}` with the key in the `X-Api-Key` header.

After 10 wrong keys in 10 minutes from the same IP, the endpoint answers 429 for a while. If the key leaks, regenerate it in the same card.

## Updating

```bash
cd /path/to/orquestarr
# 1) Backup first (recommended)
docker compose exec orquestarr python -m app.cli backup
# 2) Change ORQUESTARR_VERSION in .env to the new tag
#    (and replace docker-compose.yml if the new version changes it)
# 3) Pull and restart
docker compose pull
docker compose up -d
```

- Database migrations are applied automatically at startup (`schema_migrations` table).
- Jobs that were running are recovered and retried; they are not duplicated.
- Models already downloaded to `/data/models` are reused.

## Uninstalling

```bash
docker compose down
```
This stops and removes the containers. The `.lrc` files created stay next to the music. You can delete `APP_DATA_PATH` by hand if you no longer need it.

## Regaining access

```bash
docker compose exec orquestarr python -m app.cli reset-password <user>
```
The command asks for the new password and signs out every session.
```bash
docker compose exec orquestarr python -m app.cli unlock
```
This one clears the lockouts caused by failed attempts.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `Permission denied` on `/data` | `APP_DATA_PATH` does not belong to `PUID:PGID` | `sudo chown -R PUID:PGID APP_DATA_PATH` |
| Tracks in "error" with "could not write" | The user cannot create files in the album folder | Grant write permission on the folders (not needed on the audio files) |
| The worker does not take jobs | Free memory below `min_free_memory_mb` | Check the Dashboard; lower the threshold or free RAM |
| The first transcription takes a long time | Model download (~1.3 GB) | Wait; it only happens the first time |
| Backend `unhealthy` | Startup error | `docker compose logs orquestarr` |
| Lidarr: "Unauthorized" when testing the webhook | Key copied wrong or notices turned off | Check **Settings → Integrations**; the key goes in *Password* |
| The notice arrives but nothing is checked | Lidarr uses another path for the music | Enter its path in *Library path in the other application*; **History** shows the ignored path |
