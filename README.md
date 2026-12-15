# ORQUESTARR

Gestor autoalojado de letras sincronizadas (`.lrc`) para bibliotecas musicales. Está pensado para un NAS modesto sin GPU (UGREEN DXP2800: Intel N100, 8 GB RAM).

Indexa su música y busca la letra en el propio archivo y en LRCLIB. Si solo existe la letra plana, la sincroniza con IA; si no hay letra, la transcribe. El resultado es un `.lrc` tradicional junto a cada canción.

**Reglas que el sistema garantiza:**
- Nunca modifica los archivos de audio.
- Nunca sobrescribe un `.lrc` existente sin su confirmación explícita.
- Nunca inventa marcas de tiempo: lo dudoso va a **Revisión**.

## Funciones

- **Escaneo incremental** (cada 24 h por defecto, configurable). Detecta archivos nuevos, modificados, movidos (por huella de contenido) y eliminados. Formatos: MP3, FLAC, M4A, AAC, OGG, OPUS, WAV y WMA.
- **Cascada de detección:**
  1. `.lrc` externo
  2. letra sincronizada incrustada (SYLT y etiquetas equivalentes)
  3. letra plana incrustada (USLT…) o `.txt` con el mismo nombre que la canción
  4. LRCLIB (artista, título, álbum y duración, con puntuación de coincidencia)
  5. Fuentes opcionales, desactivadas por defecto y en el orden que elija: Megalobiz (API pública gratuita, clave opcional), NetEase (API no oficial) y Musixmatch (solo con clave de su API oficial)
  6. IA: sincroniza la letra plana encontrada o, si no hay ninguna, transcribe

  Cada fuente se consulta también con el título limpio (sin «Remastered», «Live», «feat.»…) y con el artista principal. Una letra sincronizada de cualquier fuente tiene prioridad sobre una sin sincronizar. Si una fuente pide esperar, rechaza la clave o falla varias veces seguidas, se pausa sola y se muestra el motivo en Configuración.
- **IA en CPU:**
  - Demucs `htdemucs` para aislar la voz.
  - Faster-Whisper `small` INT8 para transcribir; **una sola inferencia ASR por trabajo**.
  - Alineación forzada wav2vec2 (whisperx) para los tiempos por palabra.
- **Validación y puntuación** de cada LRC. Los resultados de baja confianza van a revisión.
- **Escritura atómica** del `.lrc`, con el mismo nombre base que el audio.
- **Cola persistente** en SQLite:
  - Estados: `pendiente`, `buscando`, `separando`, `transcribiendo`, `alineando`, `completado`, `revisión` y `error`.
  - Acciones: pausa y reanudación, cancelación, detención controlada y reintento.
  - Sin duplicados, con recuperación tras reinicios y progreso real.
  - Horarios configurables para la IA y los escaneos automáticos (p. ej. solo de 01:00 a 08:00).
  - Tiempo restante y hora estimada de fin, calculados con los trabajos ya medidos en el propio NAS.
- **Idioma por artista o carpeta** para la transcripción y la alineación.
- **Publicación opcional en LRCLIB** (desactivada por defecto) de las letras que Orquestarr sincronizó o transcribió con IA. No necesita cuenta ni clave, y no envía nada si LRCLIB ya tiene letra sincronizada para esa canción.
- **Aviso opcional a Navidrome, Jellyfin o Plex** para que reescaneen la biblioteca, una sola vez cuando la cola queda vacía.
- **Interfaz web en español:**
  - Panel
  - Biblioteca: filtros por columna y rápidos, orden por cabecera, vistas por artista y álbum, y acciones masivas sobre la selección, la página, artistas o álbumes completos, o todo lo filtrado
  - Procesamiento
  - Revisión: selección múltiple con acciones masivas, comparación lado a lado con el `.lrc` existente, reproductor, editor de tiempos línea a línea, modo "tap", desplazamiento de todas las líneas o desde una línea, atajos de teclado, edición LRC en bruto y validación en vivo
  - Omitir canciones (instrumentales): no se vuelven a buscar ni transcribir; se deshace desde Biblioteca
  - Configuración: herramienta para reparar `.lrc` con líneas duplicadas (con confirmación y copia previa)
  - Ajustes
  - Historial
- **Seguridad:**
  - Configuración inicial con token de un solo uso; no hay contraseñas por defecto.
  - Contraseñas con scrypt.
  - Cookies `HttpOnly`/`SameSite`/`Secure` y protección CSRF.
  - Bloqueo progresivo ante fuerza bruta.
  - Protección contra path traversal y CSP.
  - Contenedores sin root, con sistema de archivos de solo lectura y sin capacidades.
- **Preparado para Enhanced LRC:** los tiempos por palabra ya se guardan, aunque todavía no se exportan.

## Arquitectura en breve

| Contenedor | Rol | Puertos |
|---|---|---|
| `orquestarr` | FastAPI, frontend React, autenticación, planificador, cola, SQLite. Es el único que escribe `.lrc` | `8080` publicado |
| `orquestarr-worker` | Demucs, Whisper y alineación; un trabajo de IA a la vez; `/music` en solo lectura | ninguno |

El worker se comunica con el backend por una API interna (`:8090`, token Bearer) dentro de la red Docker del proyecto. No hay Redis ni Postgres.

Más detalle en [docs/arquitectura.md](docs/arquitectura.md).

## Instalación rápida

Solo se necesitan dos archivos: [docker-compose.yml](docker-compose.yml), que es autónomo, y [.env.example](.env.example). Las imágenes se descargan ya compiladas de GHCR, porque GitHub Actions las publica con cada tag `vX.Y.Z`. No hace falta clonar el repositorio ni compilar en el NAS.

1. Cree en el NAS la carpeta de datos con el propietario `PUID:PGID`. La carpeta de la música ya debe existir.
2. Despliegue de una de estas dos formas:
   - **Dockhand (recomendado):** Stacks → Create, pegue el compose y, en el panel de variables, el `.env.example` con sus valores. Requiere el registro `ghcr.io` configurado con un token `read:packages`. Paso a paso en [docs/dockhand.md](docs/dockhand.md).
   - **CLI:** copie los dos archivos, guarde el segundo como `.env` y ejecute `docker login ghcr.io && docker compose up -d`. Guía en [docs/instalacion.md](docs/instalacion.md).
3. Busque `Token de un solo uso` en los logs del contenedor `orquestarr`.

Abra `http://IP_DEL_NAS:8080`, cree el administrador con el token y lance el primer escaneo desde el Panel.

Guía completa: [docs/instalacion.md](docs/instalacion.md). Acceso remoto por HTTPS: [docs/nginx-proxy-manager.md](docs/nginx-proxy-manager.md). Respaldos: [docs/respaldo-restauracion.md](docs/respaldo-restauracion.md).

### Variables principales (`.env`)

| Variable | Por defecto | Descripción |
|---|---|---|
| `ORQUESTARR_VERSION` | `0.6.0` | Etiqueta de imagen a desplegar (`main` = última de la rama) |
| `ORQUESTARR_IMAGE_REPO` | `ghcr.io/chalomadek` | Registro de las imágenes |
| `ORQUESTARR_PULL_POLICY` | `missing` | `missing` o `always` (con `ORQUESTARR_VERSION=main`) |
| `MUSIC_PATH` | — | Biblioteca musical en el host (→ `/music`) |
| `APP_DATA_PATH` | — | Datos persistentes (→ `/data`: `config`, `database`, `models`, `temp`, `logs`, `backups`) |
| `ORQUESTARR_PORT` | `8080` | Puerto web |
| `ORQUESTARR_BIND` | `0.0.0.0` | `127.0.0.1` para aceptar solo tráfico a través del proxy local |
| `TZ` | `America/Santiago` | Zona horaria |
| `PUID` / `PGID` | `1000` | Usuario de los contenedores |
| `WORKER_CPUS` / `WORKER_MEM_LIMIT` | `3.0` / `5g` | Límites del worker |
| `BACKEND_CPUS` / `BACKEND_MEM_LIMIT` | `1.0` / `512m` | Límites del backend |
| `COOKIE_SECURE` | `auto` | `Secure` automático detrás de HTTPS |

Los ajustes de funcionamiento se cambian desde **Ajustes** en la web y se guardan en la base de datos. Incluyen el intervalo de escaneo, los umbrales de LRCLIB y de guardado automático, el modelo de Whisper, los hilos de CPU, la memoria mínima libre, los patrones de exclusión y los respaldos.

## Recursos y rendimiento

- Se ejecuta **un solo trabajo de IA a la vez**, en un proceso hijo con `nice 10` que libera la memoria al terminar.
- El worker solo toma un trabajo si hay al menos `min_free_memory_mb` (2500 MB) realmente disponibles.
- Si la memoria libre cae bajo 300 MB durante un trabajo, se detiene y se pospone.
- Modelos descargados la primera vez en `/data/models`: ~1,3 GB (Whisper small 464 MB, wav2vec2 ES+EN 721 MB, htdemucs 81 MB).

Mediciones reales **en la máquina de desarrollo** (CPU x86_64 de escritorio, contenedor limitado a 3 CPU y 5 GB). **No se midieron en un N100**:

| Prueba | Duración del audio | Tiempo | Pico de RAM (proceso) |
|---|---|---|---|
| Transcribir ES (Demucs + Whisper + alineación) | 27 s | ~66 s, incluida la descarga de modelos | 1,89 GB |
| Transcribir EN | 27 s | — | 1,99 GB |
| Alinear letra conocida ES/EN | 27 s | ~33 s | ~1,4 GB |
| Transcribir canción de 4 min 7 s (modelos ya en caché) | 247 s | 284 s | 2,06 GB |
| Alinear letra conocida, misma canción | 247 s | 253 s | 2,08 GB |

En la máquina de desarrollo, con 3 CPU, el trabajo avanza más o menos en tiempo real: una canción de 4 minutos tarda unos 4 a 5 minutos. Demucs se lleva la mayor parte. El pico de memoria se mantiene por debajo de 2,1 GB, lejos del límite de 5 GB.

En un N100 se espera un ritmo entre 2 y 3 veces más lento (**estimación, no medición**), es decir, unos 10 a 15 minutos por canción de 4 minutos, o sea entre 100 y 140 canciones por día de IA continua. Con una biblioteca grande, la mayor parte de las letras debería resolverse sin IA: incrustadas, `.lrc` o LRCLIB, que tarda segundos por pista. La IA queda para el resto y avanza de noche.

## Limitaciones conocidas (honestas)

- **No probado en un N100 real.** Los tiempos de arriba son de la máquina de desarrollo.
- **Precisión con canto real no validada a fondo.** Las pruebas automáticas con IA usaron voz sintética (espeak) mezclada con música. Con voz cantada, efectos o coros, Whisper y wav2vec2 cometen más errores. Por eso el umbral de guardado automático es conservador y existe la pantalla de Revisión.
- **Calibración heurística de la confianza.** La puntuación combina probabilidades del modelo con reglas de validación; no está calibrada estadísticamente.
- **Idiomas.** La alineación se probó en español e inglés. Otros idiomas dependen de que whisperx tenga un modelo wav2vec2 para ellos; si no lo tiene, el resultado va a revisión.
- **Escritura en la biblioteca.** Para crear `.lrc`, el usuario `PUID` necesita permiso de escritura en las carpetas de la música. El único archivo extra que aparece, solo durante milisegundos, es el temporal oculto de la escritura atómica (`.nombre.orqtmp-xxxx.lrc`).
- **Enhanced LRC.** Todavía no se genera.
- **WMA.** Se reproduce en la web mediante transcodificación con ffmpeg, porque los navegadores no lo soportan de forma nativa.

## Pruebas

```bash
sh scripts/run-tests.sh
```

El script ejecuta pytest dentro de las imágenes Docker, con las mismas versiones que producción.

**Backend: 129 pruebas, todas pasan** (en local y en la imagen Python 3.12). Cubren los 15 escenarios obligatorios:

| # | Escenario | Prueba |
|---|---|---|
| 1 | Letra incrustada (SYLT y USLT) | `test_pipeline.py` |
| 2 | `.lrc` externo | `test_pipeline.py` |
| 3 | LRCLIB sincronizada | `test_pipeline.py`, `test_lrclib.py` |
| 4 | LRCLIB plana → alinear | `test_pipeline.py` |
| 5 | Sin letra → transcribir | `test_pipeline.py` |
| 6 | Transcripción dudosa → revisión | `test_queue_worker_api.py` |
| 7 | Interrupción del worker | `test_queue_worker_api.py` |
| 8 | Recuperación tras reinicio de Docker | `test_queue_worker_api.py` |
| 9 | Archivos movidos y eliminados | `test_pipeline.py` |
| 10 | Español e inglés | `test_queue_worker_api.py` + prueba de IA real |
| 11 | Conflicto con `.lrc` existente | `test_pipeline.py`, `test_paths_writer.py` |
| 12 | El audio nunca se modifica (hash) | `test_pipeline.py` |
| 13 | Sin sobrescritura | `test_paths_writer.py` |
| 14 | Sin trabajos duplicados | `test_pipeline.py`, `test_queue_worker_api.py` |
| 15 | Memoria limitada | `test_worker_unit.py` (el worker no reclama trabajos bajo presión) |

LRCLIB se simula en las pruebas con un transporte falso de httpx, así que no se hacen llamadas reales. Eso incluye la publicación: el desafío, la prueba de trabajo y el envío se prueban contra el simulador, nunca contra lrclib.net.

**Worker: 10 pruebas unitarias, todas pasan.** Cubren la detección de idioma, Viterbi CTC con datos sintéticos, las métricas de calidad, el control de memoria y que la decodificación no altera el archivo.

**Pruebas con modelos reales**, ejecutadas a mano con `worker/tests/ai_smoke.py`:
- Transcripción y alineación ES/EN dentro de la imagen del worker con límites de 3 CPU y 5 GB.
- En la alineación, las líneas empezaron entre 3,08 y 3,10 s cuando el inicio real era 3,0 s.

**Prueba de extremo a extremo con Docker Compose:**
- Configuración inicial, escaneo, `.lrc` externo detectado y rechazo correcto de una coincidencia falsa en LRCLIB real.
- Transcripción y escritura de `.lrc`.
- Un tono sin voz enviado a revisión con el motivo "no se detectó voz".
- Reinicio del worker y del backend a mitad de un trabajo, con recuperación.
- Hash de los audios idéntico antes y después, `.lrc` existentes intactos y `data/temp` vacío al terminar.

## Desarrollo

```
backend/    FastAPI (app/), migraciones SQL, pruebas
worker/     orq_worker/ (separación, ASR, alineación, procesador), pruebas
frontend/   React 19 + TypeScript + Vite
docker/     Dockerfiles
docker-compose.build.yml  override para compilar las imágenes localmente (desarrollo)
scripts/    init.sh (opcional), run-tests.sh, backup.sh
docs/       Dockhand, instalación, NPM, respaldo, arquitectura
.github/    GitHub Actions: compila, prueba y publica las imágenes en GHCR
```

Las dependencias están fijadas en `requirements.lock` y `package-lock.json`. Para el backend en local:

```bash
cd backend
pip install -r requirements-dev.lock
pytest
```

Para el frontend en local:

```bash
cd frontend
npm ci
npm run dev
```

El servidor de desarrollo hace de proxy de `/api` hacia `localhost:8080`.

### CLI de administración

```bash
docker compose exec orquestarr python -m app.cli <comando>
```

Comandos: `reset-password <usuario>`, `unlock`, `setup-token`, `backup`, `restore <archivo>`, `migrate`.
