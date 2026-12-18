# Arquitectura y compatibilidad

*English: [en/architecture.md](en/architecture.md)*

## Componentes

```
                 LAN :8080  /  NPM (HTTPS)
                        │
┌───────────────────────▼────────────────────────┐
│ orquestarr  (FastAPI + React compilado)         │
│  · API pública :8080 (sesión + CSRF)            │
│  · API interna :8090 (Bearer, sin publicar)     │
│  · Planificador: escaneo, búsqueda LRCLIB,      │
│    recuperación, respaldos                      │
│  · Cola persistente en SQLite (WAL)             │
│  · Único proceso que ESCRIBE en /music          │
└───────────────────────▲────────────────────────┘
                        │ red Docker "orquestarr-internal"
┌───────────────────────┴────────────────────────┐
│ orquestarr-worker  (sin puertos)               │
│  · Pide un trabajo de IA cada vez (claim)      │
│  · Proceso hijo por trabajo (spawn, nice 10)   │
│  · Demucs → Faster-Whisper → alineación        │
│  · /music montado en SOLO LECTURA              │
│  · Temporales en /data/temp/job-N              │
└────────────────────────────────────────────────┘
```

- **Sin Redis ni Postgres.** La cola es la tabla `jobs` de SQLite. Las transacciones usan `BEGIN IMMEDIATE`, y un índice único parcial (`ux_jobs_active_track`) impide tener dos trabajos activos para la misma pista.
- **Comunicación interna:** el worker solo habla con `http://orquestarr:8090` usando un token Bearer que se genera la primera vez en `/data/config/internal.token`. El puerto 8090 no se publica.
- **El worker nunca escribe en la biblioteca.** Devuelve las líneas con sus tiempos al backend, que valida, puntúa y escribe el `.lrc` (o lo envía a revisión).

## Flujo de detección de letras

| Orden | Fuente | Resultado |
|---|---|---|
| 1 | `.lrc` externo con el mismo nombre | Se valida y se registra; **nunca se modifica** |
| 2 | Letra sincronizada incrustada (ID3 SYLT, o LRC dentro de USLT/Vorbis/MP4) | Se escribe el `.lrc` |
| 3 | Letra plana incrustada (USLT, `LYRICS`, `©lyr`) | Trabajo de IA "alinear" |
| 4 | LRCLIB `/api/get` (artista, título, álbum, duración) y `/api/search` como respaldo | Sincronizada → `.lrc`; plana → alinear; instrumental → marcada |
| 5 | Sin letra | Trabajo de IA "transcribir" |

### Coincidencias en LRCLIB

Cada candidato recibe una puntuación: 0,45·título + 0,35·artista + 0,20·duración, sobre texto normalizado (sin acentos, sin "feat.", sin "(Remastered)", etc.).

- Si la duración difiere más de 8 s, el candidato se descarta.
- Si dos candidatos quedan cerca y sus letras son distintas, el caso se marca como ambiguo y va a revisión.
- El umbral es configurable (`lrclib_min_score`, por defecto 0,80).

### Trabajos de IA (una sola inferencia ASR por trabajo)

- **Transcribir:**
  1. Demucs `htdemucs` aísla la voz.
  2. Faster-Whisper `small` (CPU, INT8, VAD) transcribe una sola vez.
  3. Sus segmentos pasan directamente a `whisperx.align()` (wav2vec2) para obtener tiempos por palabra.
  4. Con las palabras se arman las líneas.
- **Alinear (letra conocida):**
  1. Demucs separa la voz.
  2. Las emisiones wav2vec2 se calculan por bloques de 20 s con 1 s de contexto.
  3. Una única pasada de Viterbi CTC global (2N+1 estados) recorre la canción completa.

  Esto evita que la atención de wav2vec2 sobre toda la canción dispare la memoria, y evita errores en los bordes entre segmentos. No se ejecuta Whisper.
- Si la voz aislada está por debajo de −50 dBFS, el resultado es "no se detectó voz" y va a revisión, sin inventar tiempos.

### Detección de instrumentales

Se hace en dos momentos y nunca omite una canción por su cuenta: la envía a **Revisión** para que usted decida.

1. **Antes de la IA**, si LRCLIB no encontró letra: el título contiene una palabra de la lista (`instrumental`, `karaoke`, `off vocal`…) o el género está en la lista (`Instrumental`, `Classical`, `Ambient`). Ambas listas se editan en **Configuración → Inteligencia artificial**.
2. **Después de Demucs**, en una transcripción: la voz aislada queda más de 30 dB por debajo de la mezcla y hay voz en menos del 2 % de los tramos. Las medidas se guardan en las métricas del trabajo (`voice`). Estos umbrales no se han ajustado todavía con música real.

**Volver a transcribir** a mano (desde Revisión o como acción masiva) se salta las dos comprobaciones.

### Calidad y revisión

`lyrics/lrc.py` valida cada resultado:
- tiempos crecientes y dentro de la duración;
- líneas no vacías;
- huecos y duplicados razonables;
- etiquetas bien formadas.

A partir de esa validación calcula una puntuación. Con IA, la puntuación combina la confianza del ASR o de la alineación con la validación. Bajo `auto_save_min_score` (0,70), el resultado va a **Revisión**, donde se edita con reproductor y se guarda solo cuando usted lo decide.

### Escritura del `.lrc`

1. Se crea un temporal oculto en la misma carpeta (`.<nombre>.orqtmp-xxxx.lrc`) y se hace `fsync`.
2. `os.link()` crea el nombre final, y falla si ya existe un archivo con ese nombre. En sistemas sin enlaces duros se usa `O_CREAT|O_EXCL`.
3. El temporal se elimina.

Así un `.lrc` existente nunca se pisa por accidente. El temporal existe solo durante milisegundos; es la única excepción a "no hay temporales en la biblioteca" y es necesaria para que la escritura sea atómica. El escáner ignora esos nombres.

Sobrescribir requiere confirmación explícita en la interfaz, y el archivo anterior se copia antes a `/data/backups/lrc/`.

Los audios se abren en modo lectura, tanto con mutagen como con ffmpeg. Las pruebas verifican que su hash no cambia. La única excepción es la opción siguiente, desactivada por defecto.

### Letra dentro del archivo (opcional)

Con *Escribir también la letra dentro del archivo de audio* activado, cada `.lrc` guardado se escribe además en la etiqueta de letra del audio: USLT en MP3 y WAV, `LYRICS` en FLAC, OGG y Opus, `©lyr` en M4A y `WM/Lyrics` en WMA. El AAC sin contenedor (ADTS) no admite etiquetas y se omite.

1. Un proceso en segundo plano toma una canción a la vez.
2. Copia el audio a un temporal oculto en la misma carpeta (`.<nombre>.orqtmp-xxxx.<ext>`), después de comprobar que hay espacio libre.
3. Escribe la etiqueta en la copia, la vuelve a leer y comprueba con ffprobe que la duración no cambió.
4. Si el original no cambió mientras tanto, la copia lo reemplaza con `os.replace`. Si algo falla, el original queda intacto y el temporal se borra.
5. Se actualizan el tamaño, la fecha y la huella guardados de la pista, para que el escáner no la vuelva a procesar.

Al reemplazar el archivo puede cambiar su inodo, y su dueño si el contenedor no puede conservarlo. Si el archivo ya trae una letra que no escribió Orquestarr, espera confirmación, y antes de reemplazarla se respalda en `/data/backups/embedded/`. El `.lrc` se mantiene siempre.

## Aviso de importación

`POST /api/hooks/import` recibe los avisos de Lidarr (o un JSON con `path`/`paths`). No usa sesión; exige su propia clave, comparada en tiempo constante, y bloquea por IP tras 10 fallos en 10 minutos. Las rutas recibidas se traducen a `/music` con los prefijos configurados, y las que caen fuera de la biblioteca se ignoran. Los avisos que llegan juntos se agrupan durante 5 segundos, y después se escanean solo esas carpetas.

### Preparado para Enhanced LRC

Los tiempos por palabra que produce la alineación se guardan en `lyrics.details` (JSON). Además, el parser conserva las etiquetas `<mm:ss.xx>` de palabra. Para generar Enhanced LRC en el futuro bastará con añadir un serializador; no hará falta volver a procesar.

## Cola y estados

`pending → searching → (completed | review | pending IA)`, y en los trabajos de IA `separating → transcribing → aligning → completed | review | error`.

- **Pausa:** se dejan de reclamar trabajos; el que esté en curso termina. **Detención controlada:** pausa más cancelación del trabajo actual.
- **Cancelar:** el backend marca el trabajo; el worker lo ve en su siguiente latido (cada 2 s mientras procesa), avisa al proceso hijo y, si este no termina en 30 s, lo mata.
- **Reintentos:** tienen espera exponencial. Por defecto se hacen 3 intentos y después el trabajo pasa a `error` (con reintento manual).
- **Recuperación:**
  - Al arrancar el backend, los trabajos que llevan un tiempo sin latido vuelven a `pending`.
  - Cuando el worker se presenta (`hello`), los trabajos que tenía asignados vuelven a la cola y se borran los temporales antiguos.
- **El progreso es real:** viene del callback de Demucs, del avance de los segmentos de Whisper y del avance de la alineación. Nunca se simula.

## Recursos (N100, 8 GB)

- Se ejecuta un solo trabajo de IA a la vez, en un proceso hijo que libera toda su memoria al terminar.
- `cpu_threads` (3 por defecto) limita torch, CTranslate2 y OpenMP. Docker limita además el worker a `WORKER_CPUS=3` y `WORKER_MEM_LIMIT=5g` sin swap adicional.
- **Control previo:** antes de reclamar un trabajo, el worker comprueba la memoria realmente disponible. Lee MemAvailable o el cgroup (sin contar la caché inactiva) y la presión PSI. Si queda menos de `min_free_memory_mb` (2500 MB), espera.
- **Freno de emergencia:** si durante el trabajo la memoria libre cae bajo `WORKER_EMERGENCY_FREE_MB`, el trabajo se mata y se pospone, no se marca como error.

## Versiones verificadas

Todas están fijadas en archivos `.lock` y se instalaron en `python:3.12-slim-bookworm`.

| Componente | Versión | Nota |
|---|---|---|
| Python | 3.12 (slim-bookworm) | |
| torch / torchaudio | 2.8.0+cpu | Índice CPU de PyTorch; sin CUDA |
| faster-whisper | 1.2.1 | ctranslate2 4.9.3 (INT8 en AVX2: el N100 lo soporta) |
| demucs | 4.1.0 | Pesos `htdemucs` desde HF Hub, con respaldo en AWS |
| whisperx | 3.8.6 | **instalado con `--no-deps`** (ver abajo) |
| transformers | 4.57.6 | Modelos wav2vec2 para la alineación |
| numpy / pandas | 2.2.6 / 3.1.2 | |
| FastAPI / uvicorn | 0.168.0 / 0.56.0 | |
| mutagen | 1.48.1 | Lectura de etiquetas (y escritura, solo con la opción de letra dentro del archivo) |
| httpx | 0.29.0 | Cliente LRCLIB |
| React / Vite / TypeScript | 19.3.1 / 8.4.2 / 5.9.3 | Compilado en la imagen (node:22) |
| ffmpeg | el de Debian bookworm | Decodificación y transcodificación WMA |

### Por qué whisperx va con `--no-deps`

whisperx 3.8.x declara como dependencias pyannote-audio 4 (diarización), torch ~2.8 con extras y otras bibliotecas que Orquestarr no usa.

- pyannote 4 añade cientos de MB y requiere un token de Hugging Face. Además, sus fijaciones chocan con el conjunto CPU.
- Orquestarr usa solo `whisperx.load_align_model` y `whisperx.align`, que dependen de torch, torchaudio, transformers, nltk y pandas, y todas esas se instalan explícitamente.
- El `__init__` de whisperx importa sus módulos de forma diferida, así que importar `whisperx` no carga pyannote.
- Esto se verificó con pruebas reales de alineación en la imagen.

### Modelos de alineación por idioma

whisperx elige un modelo wav2vec2 por idioma. Se probaron español e inglés (pipelines de torchaudio `VOXPOPULI_ASR_BASE_10K_ES` y `WAV2VEC2_ASR_BASE_960H`). whisperx define modelos para otros idiomas comunes (fr, de, it, pt, ja, zh…), pero no se probaron. Si un idioma no tiene modelo, el trabajo va a revisión con un mensaje claro.
