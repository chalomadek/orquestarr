# Architecture and compatibility

*Español: [../arquitectura.md](../arquitectura.md)*

## Components

```
                 LAN :8080  /  NPM (HTTPS)
                        │
┌───────────────────────▼────────────────────────┐
│ orquestarr  (FastAPI + built React)             │
│  · Public API :8080 (session + CSRF)            │
│  · Internal API :8090 (Bearer, not published)   │
│  · Scheduler: scan, LRCLIB lookup,              │
│    recovery, backups                            │
│  · Persistent queue in SQLite (WAL)             │
│  · Only process that WRITES to /music           │
└───────────────────────▲────────────────────────┘
                        │ Docker network "orquestarr-internal"
┌───────────────────────┴────────────────────────┐
│ orquestarr-worker  (no ports)                  │
│  · Claims one AI job at a time                 │
│  · Child process per job (spawn, nice 10)      │
│  · Demucs → Faster-Whisper → alignment         │
│  · /music mounted READ-ONLY                    │
│  · Temporary files in /data/temp/job-N         │
└────────────────────────────────────────────────┘
```

- **No Redis or Postgres.** The queue is SQLite's `jobs` table. Transactions use `BEGIN IMMEDIATE`, and a partial unique index (`ux_jobs_active_track`) prevents two active jobs for the same track.
- **Internal communication:** the worker only talks to `http://orquestarr:8090` with a Bearer token generated on first start in `/data/config/internal.token`. Port 8090 is not published.
- **The worker never writes to the library.** It returns the timed lines to the backend, which validates, scores and writes the `.lrc` (or sends it to Review).

## Lyrics detection flow

| Order | Source | Result |
|---|---|---|
| 1 | External `.lrc` with the same name | Validated and recorded; **never modified** |
| 2 | Embedded synced lyrics (ID3 SYLT, or LRC inside USLT/Vorbis/MP4) | The `.lrc` is written |
| 3 | Embedded plain lyrics (USLT, `LYRICS`, `©lyr`) | AI "align" job |
| 4 | LRCLIB `/api/get` (artist, title, album, duration) with `/api/search` as fallback | Synced → `.lrc`; plain → align; instrumental → flagged |
| 5 | No lyrics | AI "transcribe" job |

### LRCLIB matching

Each candidate gets a score: 0.45·title + 0.35·artist + 0.20·duration, on normalized text (no accents, no "feat.", no "(Remastered)", etc.).

- If the duration differs by more than 8 s, the candidate is discarded.
- If two candidates score close together and their lyrics differ, the case is flagged as ambiguous and goes to Review.
- The threshold is configurable (`lrclib_min_score`, 0.80 by default).

### AI jobs (a single ASR inference per job)

- **Transcribe:**
  1. Demucs `htdemucs` isolates the vocals.
  2. Faster-Whisper `small` (CPU, INT8, VAD) transcribes once.
  3. Its segments go straight to `whisperx.align()` (wav2vec2) to get per-word timings.
  4. Lines are built from the words.
- **Align (known lyrics):**
  1. Demucs separates the vocals.
  2. wav2vec2 emissions are computed in 20 s blocks with 1 s of context.
  3. A single global CTC Viterbi pass (2N+1 states) runs over the whole song.

  This avoids wav2vec2 attention over the whole song blowing up memory, and avoids errors at the borders between segments. Whisper is not run.
- If the isolated vocals are below −50 dBFS, the result is "no voice detected" and it goes to Review, without making up timings.

### Instrumental detection

It happens at two points and never skips a track on its own: it sends it to **Review** so you decide.

1. **Before the AI**, if LRCLIB found no lyrics: the title contains a word from the list (`instrumental`, `karaoke`, `off vocal`…) or the genre is in the list (`Instrumental`, `Classical`, `Ambient`). Both lists are edited in **Settings → Artificial intelligence**.
2. **After Demucs**, in a transcription: the isolated vocals are more than 30 dB below the mix and there is voice in less than 2 % of the frames. The measurements are stored in the job metrics (`voice`). These thresholds have not been tuned on real music yet.

A manual **Re-transcribe** (from Review or as a bulk action) skips both checks.

### Quality and review

`lyrics/lrc.py` validates each result:
- increasing timestamps within the duration;
- non-empty lines;
- reasonable gaps and duplicates;
- well-formed tags.

From that validation it computes a score. With AI, the score combines the ASR or alignment confidence with the validation. Below `auto_save_min_score` (0.70), the result goes to **Review**, where you edit it with a player and save it only when you decide.

### Writing the `.lrc`

1. A hidden temporary file is created in the same folder (`.<name>.orqtmp-xxxx.lrc`) and `fsync`ed.
2. `os.link()` creates the final name, and fails if a file with that name already exists. On systems without hard links, `O_CREAT|O_EXCL` is used.
3. The temporary file is removed.

This way an existing `.lrc` is never overwritten by accident. The temporary file exists for milliseconds; it is the only exception to "no temporary files in the library" and is needed for the write to be atomic. The scanner ignores those names.

Overwriting requires explicit confirmation in the interface, and the previous file is first copied to `/data/backups/lrc/`.

Audio files are opened read-only, both with mutagen and with ffmpeg. The tests check that their hash does not change. The only exception is the next option, off by default.

### Lyrics inside the file (optional)

With *Also write the lyrics into the audio file* turned on, every saved `.lrc` is also written into the audio's lyrics tag: USLT in MP3 and WAV, `LYRICS` in FLAC, OGG and Opus, `©lyr` in M4A and `WM/Lyrics` in WMA. Raw AAC (ADTS) has no tags and is skipped.

1. A background task takes one track at a time.
2. It copies the audio to a hidden temporary file in the same folder (`.<name>.orqtmp-xxxx.<ext>`), after checking there is enough free space.
3. It writes the tag into the copy, reads it back and checks with ffprobe that the duration did not change.
4. If the original did not change in the meantime, the copy replaces it with `os.replace`. If anything fails, the original stays intact and the temporary file is deleted.
5. The track's stored size, date and fingerprint are updated, so the scanner does not process it again.

Replacing the file may change its inode, and its owner if the container cannot keep it. If the file already has lyrics not written by Orquestarr, it waits for confirmation, and before replacing them they are backed up to `/data/backups/embedded/`. The `.lrc` is always kept.

### Ready for Enhanced LRC

The per-word timings produced by alignment are stored in `lyrics.details` (JSON). The parser also keeps per-word `<mm:ss.xx>` tags. Generating Enhanced LRC later only needs a serializer; nothing has to be processed again.

## Import notice

`POST /api/hooks/import` receives Lidarr's notices (or JSON with `path`/`paths`). It uses no session; it requires its own key, compared in constant time, and locks out an IP after 10 failures in 10 minutes. Received paths are mapped to `/music` with the configured prefixes, and those outside the library are ignored. Notices that arrive together are grouped for 5 seconds, then only those folders are scanned.

## Queue and states

`pending → searching → (completed | review | pending AI)`, and for AI jobs `separating → transcribing → aligning → completed | review | error`.

- **Pause:** no more jobs are claimed; the running one finishes. **Graceful stop:** pause plus cancelling the current job.
- **Cancel:** the backend flags the job; the worker sees it on its next heartbeat (every 2 s while processing), tells the child process and kills it if it has not finished within 30 s.
- **Retries:** with exponential backoff. By default there are 3 attempts, then the job goes to `error` (with a manual retry).
- **Recovery:**
  - When the backend starts, jobs without a heartbeat for a while go back to `pending`.
  - When the worker introduces itself (`hello`), the jobs it had claimed go back to the queue and old temporary files are deleted.
- **Progress is real:** it comes from the Demucs callback, Whisper's segment progress and alignment progress. It is never simulated.

## Resources (N100, 8 GB)

- One AI job runs at a time, in a child process that frees all its memory when it ends.
- `cpu_threads` (3 by default) limits torch, CTranslate2 and OpenMP. Docker also limits the worker to `WORKER_CPUS=3` and `WORKER_MEM_LIMIT=5g` with no extra swap.
- **Pre-check:** before claiming a job, the worker checks the memory actually available. It reads MemAvailable or the cgroup (not counting inactive cache) and PSI pressure. If less than `min_free_memory_mb` (2500 MB) is left, it waits.
- **Emergency brake:** if free memory drops below `WORKER_EMERGENCY_FREE_MB` during a job, the job is killed and postponed, not marked as an error.

## Verified versions

All are pinned in `.lock` files and were installed on `python:3.12-slim-bookworm`.

| Component | Version | Note |
|---|---|---|
| Python | 3.12 (slim-bookworm) | |
| torch / torchaudio | 2.8.0+cpu | PyTorch CPU index; no CUDA |
| faster-whisper | 1.2.1 | ctranslate2 4.9.3 (INT8 on AVX2: the N100 supports it) |
| demucs | 4.1.0 | `htdemucs` weights from HF Hub, with AWS as fallback |
| whisperx | 3.8.6 | **installed with `--no-deps`** (see below) |
| transformers | 4.57.6 | wav2vec2 models for alignment |
| numpy / pandas | 2.2.6 / 3.1.2 | |
| FastAPI / uvicorn | 0.168.0 / 0.56.0 | |
| mutagen | 1.48.1 | Tag reading (and writing, only with the embedded-lyrics option) |
| httpx | 0.29.0 | LRCLIB client |
| React / Vite / TypeScript | 19.3.1 / 8.4.2 / 5.9.3 | Built in the image (node:22) |
| ffmpeg | Debian bookworm's | Decoding and WMA transcoding |

### Why whisperx uses `--no-deps`

whisperx 3.8.x declares pyannote-audio 4 (diarization), torch ~2.8 with extras and other libraries Orquestarr does not use as dependencies.

- pyannote 4 adds hundreds of MB and requires a Hugging Face token. Its pins also clash with the CPU set.
- Orquestarr only uses `whisperx.load_align_model` and `whisperx.align`, which depend on torch, torchaudio, transformers, nltk and pandas, all installed explicitly.
- whisperx's `__init__` imports its modules lazily, so importing `whisperx` does not load pyannote.
- This was verified with real alignment tests in the image.

### Alignment models per language

whisperx picks a wav2vec2 model per language. Spanish and English were tested (torchaudio pipelines `VOXPOPULI_ASR_BASE_10K_ES` and `WAV2VEC2_ASR_BASE_960H`). whisperx defines models for other common languages (fr, de, it, pt, ja, zh…), but they were not tested. If a language has no model, the job goes to Review with a clear message.
