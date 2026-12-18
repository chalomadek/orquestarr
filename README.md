<div align="center">

# Orquestarr

**Synced lyrics (`.lrc`) for your whole music library, on your own server.**

It finds the lyrics for every track, syncs them with AI when needed and saves an `.lrc` next to each file,<br>
ready for Navidrome, Jellyfin, Plex or any player that reads synced lyrics.

[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue)](LICENSE)
[![Version](https://img.shields.io/github/v/tag/chalomadek/orquestarr?label=version&sort=semver)](CHANGELOG.md)
[![Images](https://github.com/chalomadek/orquestarr/actions/workflows/images.yml/badge.svg)](https://github.com/chalomadek/orquestarr/actions/workflows/images.yml)

**English** · [Español](README.es.md)

![Review: comparing new lyrics with the existing .lrc](docs/images/review-compare.png)

</div>

## What is Orquestarr?

Many players show the lyrics as the song plays, but only if there is an `.lrc` file with the time of each line. Getting those files for hundreds or thousands of tracks is tedious: some lyrics are online already synced, others only as plain text, and others are nowhere to be found.

Orquestarr does this automatically, without supervision:

1. **Scans your library** and detects new, changed, moved or removed tracks.
2. **Looks for the lyrics** in what you already have (an `.lrc`, lyrics embedded in the tags or a `.txt`) and in [LRCLIB](https://lrclib.net), a free database of synced lyrics. Optionally, in other sources.
3. **Uses AI only when needed:** if it finds lyrics without times, it syncs them with the audio; if it finds none, it transcribes them. Everything runs on the CPU, no GPU needed.
4. **Writes an `.lrc`** next to each track. Anything uncertain is not written: it goes to **Review**, where you approve or fix it in an editor with a built-in player.

It is designed for a modest NAS or home server (for example, an Intel N100 with 8 GB of RAM) and is installed with Docker Compose.

### What Orquestarr never does

- **It never changes your audio files** unless you ask. Music is only read and an `.lrc` is written next to it. Writing the lyrics inside the file too is an option, off by default.
- **It never overwrites an existing `.lrc`** without your explicit confirmation, and it backs up the original first.
- **It never makes up times:** when confidence is low, the result goes to Review instead of being saved.

## Screenshots

> The screenshots use a sample library with made-up artists, tracks and lyrics. The interface is available in English and Spanish (**Settings → General → Interface language**).

**Dashboard:** lyrics coverage of the library, last scan, AI worker status and system resources.

![Dashboard](docs/images/dashboard.png)

**Library:** every track with its status and where its lyrics came from, column and quick filters, sorting by header, and bulk actions (search, sync, transcribe, skip) on the selection or on everything filtered.

![Library](docs/images/library.png)

| Artist view (also by album), with coverage and AI language | Track details: current lyrics, jobs and history |
|---|---|
| ![Library by artist](docs/images/artists.png) | ![Track details](docs/images/track-details.png) |

**Processing:** the job queue with real progress, time left estimated from measurements on your own server, pause, cancel and retry.

![Processing](docs/images/processing.png)

**Review:** line-by-line timing editor with a player, “tap” mode, time shifting, keyboard shortcuts and live validation. If the track already had an `.lrc`, both versions are compared side by side (image at the top).

![Review](docs/images/review.png)

**Settings:** organized in sections (general, library, lyrics sources, AI, schedules, integrations and system): sources and their order, schedules, language per artist or folder, media server notification, publishing to LRCLIB and maintenance tools.

![Settings](docs/images/settings.png)

## Features

**Finding lyrics**
- Incremental scan (every 24 h by default). Moved files are recognized by a content fingerprint. Formats: MP3, FLAC, M4A, AAC, OGG, OPUS, WAV and WMA.
- Search order: existing `.lrc` → embedded synced lyrics (SYLT…) → embedded plain lyrics (USLT…) or a `.txt` with the same name → LRCLIB → optional sources → AI.
- Optional sources, off by default and in the order you choose: Megalobiz, NetEase (unofficial API) and Musixmatch (only with an official API key). If a source fails or asks to wait, it pauses itself.
- Lenient search: it also tries the title without “Remastered”, “Live” or “feat.” and with the main artist only. Matches are scored by title, artist, album and duration.

**AI on the CPU** (separate container)
- [Demucs](https://github.com/adefossez/demucs) to isolate the vocals, [Faster-Whisper](https://github.com/SYSTRAN/faster-whisper) to transcribe and wav2vec2 forced alignment ([WhisperX](https://github.com/m-bain/whisperX)) for the timing.
- One job at a time, at low priority and with memory control: if memory is short, the job waits instead of failing.
- Configurable schedules (for example, AI only at night) and language per artist or folder.

**Review and control**
- Every `.lrc` is validated and scored; anything doubtful goes to Review with the reason.
- Multiple selection and bulk actions in Review, comparison with the existing `.lrc`, and skipping tracks (instrumentals) so they are not processed again.
- Likely instrumentals (by title, genre or how little voice Demucs finds) go to Review instead of producing made-up lyrics.
- Persistent queue in SQLite: no duplicate jobs, and recovery after restarts.

**Integrations (optional)**
- Lidarr (or any tool that can send a POST) tells Orquestarr when it imports music, and only that folder is checked, without waiting for the next scan.
- Notifies Navidrome, Jellyfin or Plex to rescan the library when the queue finishes.
- Also writes the lyrics into the audio file's lyrics tag (MP3, FLAC, OGG, Opus, M4A, WAV and WMA). Off by default; lyrics the file already had are not replaced without your confirmation and are backed up first.
- Publishes to LRCLIB the lyrics Orquestarr synced or transcribed, to share them with everyone. No account needed, and nothing is sent if LRCLIB already has those lyrics synced.

**Interface**
- In English and Spanish. The language is set for the whole installation in Settings, or taken from the browser. Dates and numbers follow the language's format.

**Security**
- No default passwords: the administrator is created with a one-time token shown in the logs.
- Passwords hashed with scrypt, `HttpOnly`/`SameSite`/`Secure` cookies, CSRF protection and lockout after repeated failed attempts.
- Containers run without root on a read-only file system. The AI worker publishes no ports and reads the music read-only.

## Requirements

- Linux x86_64 server (a NAS works) with Docker Engine 24+ and Docker Compose v2.
- **RAM:** 8 GB recommended. The AI worker is limited to 5 GB by default and uses about 2 GB per job.
- **Disk:** ~4 GB for the images and ~2–3 GB for data (AI models ~1.3 GB, downloaded the first time they are used).
- Write access to the music folders, to create the `.lrc` files.

## Quick install

You only need two files from this repository: [`docker-compose.yml`](docker-compose.yml) and [`.env.example`](.env.example). The prebuilt images are pulled from GitHub Container Registry.

1. Create a folder for the application data. It must belong to the user the containers will run as (`PUID:PGID`):
   ```bash
   sudo mkdir -p /path/to/orquestarr/data
   sudo chown 1000:1000 /path/to/orquestarr/data
   ```
2. Copy `docker-compose.yml` and `.env.example` into a folder, save the latter as `.env` and set at least these variables:
   ```ini
   MUSIC_PATH=/path/to/your/music
   APP_DATA_PATH=/path/to/orquestarr/data
   PUID=1000
   PGID=1000
   TZ=Europe/London
   ```
3. Start it:
   ```bash
   docker compose up -d
   ```
   If you use Portainer, Dockhand or another stack manager, paste `docker-compose.yml` as the stack and the contents of `.env` as its variables.
4. Find the initial setup token in the logs:
   ```bash
   docker compose logs orquestarr | grep -i "token"
   ```
5. Open `http://SERVER_IP:8080`, create your administrator user with that token and start the first scan from the **Dashboard**.

Detailed installation, updating, the Lidarr notice and troubleshooting: [docs/en/installation.md](docs/en/installation.md).
Remote HTTPS access with Nginx Proxy Manager: [docs/en/nginx-proxy-manager.md](docs/en/nginx-proxy-manager.md).
Backup and restore: [docs/en/backup-restore.md](docs/en/backup-restore.md).

### `.env` variables

| Variable | Default | Description |
|---|---|---|
| `ORQUESTARR_VERSION` | `0.7.0` | Version of the images to deploy |
| `MUSIC_PATH` | — | Music library on the server |
| `APP_DATA_PATH` | — | Application data: database, models, backups and logs |
| `PUID` / `PGID` | `1000` | User and group the containers run as |
| `TZ` | `UTC` | IANA time zone; used by the schedules |
| `ORQUESTARR_PORT` | `8080` | Web interface port |
| `ORQUESTARR_BIND` | `0.0.0.0` | `127.0.0.1` to accept traffic only through a local proxy |
| `WORKER_CPUS` / `WORKER_MEM_LIMIT` | `3.0` / `5g` | AI worker limits |
| `BACKEND_CPUS` / `BACKEND_MEM_LIMIT` | `1.0` / `512m` | Backend limits |
| `COOKIE_SECURE` | `auto` | `Secure` cookie set automatically behind HTTPS |
| `ORQUESTARR_IMAGE_REPO` | `ghcr.io/chalomadek` | Image registry |

Everything else (scan interval, sources, quality thresholds, Whisper model, schedules, interface language, etc.) is changed from **Settings** in the web interface.

## How it is built

| Container | What it does | Ports |
|---|---|---|
| `orquestarr` | API (FastAPI), web interface (React), queue, scheduler and SQLite database. It is the only one that writes to the music folders | `8080` |
| `orquestarr-worker` | Vocal separation, transcription and alignment; one job at a time; music read-only | none |

They talk through an internal token-protected API inside the Docker network. No Redis or Postgres needed. More detail in [docs/en/architecture.md](docs/en/architecture.md).

## Performance and limitations

- **Most lyrics do not need AI.** Lyrics you already have or that are on LRCLIB are resolved in seconds per track.
- **AI is slow on a CPU.** On the development machine (3 cores) a 4-minute track takes about 4–5 minutes, peaking at ~2 GB of RAM. On an Intel N100 the estimate is 10–15 minutes per track, but **it has not been measured**. That is why there are schedules: the AI can work at night.
- **Accuracy with real singing has not been thoroughly validated.** With choirs, effects or heavily processed vocals, transcription and alignment fail more often. The auto-save threshold is conservative and anything doubtful goes to Review.
- **Languages.** Alignment was tested in Spanish and English. Other languages depend on an alignment model existing for them; if not, the result goes to Review.
- **English translation** of the interface may contain mistakes; corrections are welcome. Server logs are still in Spanish, and History events saved before 0.7.0 are shown in the language they were stored in.
- **Enhanced LRC** (per-word timing) is not exported yet, although the times are stored.

## Development

```
backend/    FastAPI, SQL migrations and tests
worker/     separation, transcription and alignment, and tests
frontend/   React + TypeScript + Vite
docker/     Dockerfiles
scripts/    run-tests.sh, backup.sh, init.sh
docs/       installation, proxy, backup and architecture (docs/en in English)
```

Tests run inside the same Docker images as production:

```bash
sh scripts/run-tests.sh
```

There are 171 backend tests and 11 worker tests. External services such as LRCLIB are mocked, so the tests make no real calls. To build the images locally, use `docker-compose.build.yml`. The changes in each version are in the [CHANGELOG](CHANGELOG.md).

Interface texts live in `frontend/src/i18n/` (`es.ts` and `en.ts`; TypeScript checks that both have the same keys) and server messages in `backend/app/i18n/` (`es.json` and `en.json`).

Administration tools (reset password, unlock, backup, restore):

```bash
docker compose exec orquestarr python -m app.cli <command>
```

Commands: `reset-password <user>`, `unlock`, `setup-token`, `backup`, `restore <file>`, `migrate`.

## Acknowledgements

Orquestarr builds on the work of other free software projects, including:

- [LRCLIB](https://lrclib.net), the open database of synced lyrics.
- [Faster-Whisper](https://github.com/SYSTRAN/faster-whisper), [Demucs](https://github.com/adefossez/demucs) and [WhisperX](https://github.com/m-bain/whisperX) for the AI.
- [Mutagen](https://github.com/quodlibet/mutagen) for reading tags, [FastAPI](https://fastapi.tiangolo.com) and [React](https://react.dev).
- [LRCGET](https://github.com/tranxuanthang/lrcget), a reference for publishing to LRCLIB.

## License

Orquestarr is free software: you can use, study, modify and redistribute it under the terms of the [GNU Affero General Public License](LICENSE), version 3 or (at your option) any later version (`AGPL-3.0-or-later`).

In short, if you distribute Orquestarr or a modified version, or offer it to other people over a network (for example, as a web service), you must make the complete source code available to them under the same license. This summary does not replace the license text.

Orquestarr comes WITHOUT ANY WARRANTY, not even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the [LICENSE](LICENSE) file for details.

The dependencies and the AI models downloaded on first use have their own licenses.
