<div align="center">

# Orquestarr

**Letras sincronizadas (`.lrc`) para toda tu biblioteca musical, en tu propio servidor.**

Busca la letra de cada canción, la sincroniza con IA cuando hace falta y deja un `.lrc` junto a cada archivo,<br>
listo para Navidrome, Jellyfin, Plex o cualquier reproductor que lea letras sincronizadas.

[![Licencia: AGPL-3.0-or-later](https://img.shields.io/badge/licencia-AGPL--3.0--or--later-blue)](LICENSE)
[![Versión](https://img.shields.io/github/v/tag/chalomadek/orquestarr?label=versi%C3%B3n&sort=semver)](CHANGELOG.md)
[![Imágenes](https://github.com/chalomadek/orquestarr/actions/workflows/images.yml/badge.svg)](https://github.com/chalomadek/orquestarr/actions/workflows/images.yml)

[English](README.md) · **Español**

![Revisión: comparación de una letra nueva con el .lrc existente](docs/images/review-compare.png)

</div>

## ¿Qué es Orquestarr?

Muchos reproductores muestran la letra de la canción a medida que suena, pero solo si existe un archivo `.lrc` con los tiempos de cada línea. Conseguir esos archivos para cientos o miles de canciones es tedioso: algunas letras están en internet ya sincronizadas, otras solo como texto y otras no están en ningún lado.

Orquestarr se encarga de eso de forma automática y sin supervisión:

1. **Revisa tu biblioteca** y detecta las canciones nuevas, modificadas, movidas o eliminadas.
2. **Busca la letra** en lo que ya tienes (un `.lrc`, letras incrustadas en las etiquetas o un `.txt`) y en [LRCLIB](https://lrclib.net), una base de datos libre de letras sincronizadas. Opcionalmente, en otras fuentes.
3. **Usa IA solo cuando hace falta:** si encuentra la letra sin tiempos, la sincroniza con el audio; si no encuentra ninguna, la transcribe. Todo funciona en CPU, sin GPU.
4. **Escribe un `.lrc`** junto a cada canción. Lo que no es seguro no se escribe: queda en **Revisión** para que lo apruebes o corrijas en un editor con reproductor.

Está pensado para un NAS o servidor doméstico modesto (por ejemplo, un Intel N100 con 8 GB de RAM) y se instala con Docker Compose.

### Lo que Orquestarr nunca hace

- **Nunca modifica tus archivos de audio** si no se lo pides. La música se lee y se escribe un `.lrc` al lado. Escribir además la letra dentro del archivo es una opción, desactivada por defecto.
- **Nunca sobrescribe un `.lrc` existente** sin tu confirmación explícita, y antes guarda una copia del original.
- **Nunca inventa tiempos:** cuando la confianza es baja, el resultado va a Revisión en vez de guardarse.

## Capturas

> Las capturas muestran la interfaz en inglés y usan una biblioteca de ejemplo con artistas, canciones y letras inventadas. La interfaz también está en español (**Configuración → General → Idioma de la interfaz**).

**Panel:** cobertura de letras de la biblioteca, último escaneo, estado del worker de IA y recursos del sistema.

![Panel](docs/images/dashboard.png)

**Biblioteca:** todas las canciones con su estado y origen de la letra, filtros por columna y rápidos, orden por cabecera y acciones masivas (buscar, sincronizar, transcribir, omitir) sobre la selección o sobre todo lo filtrado.

![Biblioteca](docs/images/library.png)

| Vista por artista (también por álbum), con cobertura e idioma para la IA | Detalle de una canción: letra actual, trabajos e historial |
|---|---|
| ![Biblioteca por artista](docs/images/artists.png) | ![Detalle de una canción](docs/images/track-details.png) |

**Procesamiento:** la cola de trabajos con progreso real, tiempo restante estimado con mediciones del propio servidor, pausa, cancelación y reintentos.

![Procesamiento](docs/images/processing.png)

**Revisión:** editor de tiempos línea a línea con reproductor, modo «tap», desplazamiento de tiempos, atajos de teclado y validación en vivo. Si la canción ya tenía un `.lrc`, se comparan las dos versiones lado a lado (imagen de arriba).

![Revisión](docs/images/review.png)

**Configuración:** organizada en secciones (general, biblioteca, fuentes de letras, IA, horarios, integraciones y sistema): fuentes y su orden, horarios, idioma por artista o carpeta, aviso al servidor multimedia, publicación en LRCLIB y herramientas de mantenimiento.

![Configuración](docs/images/settings.png)

## Funciones

**Detección de letras**
- Escaneo incremental (cada 24 h por defecto). Reconoce archivos movidos por su huella de contenido. Formatos: MP3, FLAC, M4A, AAC, OGG, OPUS, WAV y WMA.
- Orden de búsqueda: `.lrc` existente → letra sincronizada incrustada (SYLT…) → letra de texto incrustada (USLT…) o `.txt` con el mismo nombre → LRCLIB → fuentes opcionales → IA.
- Fuentes opcionales, desactivadas por defecto y en el orden que elijas: Megalobiz, NetEase (API no oficial) y Musixmatch (solo con clave de su API oficial). Si una fuente falla o pide esperar, se pausa sola.
- Búsqueda tolerante: también prueba el título sin «Remastered», «Live» o «feat.» y solo con el artista principal. La coincidencia se puntúa por título, artista, álbum y duración.

**IA en CPU** (contenedor aparte)
- [Demucs](https://github.com/adefossez/demucs) para aislar la voz, [Faster-Whisper](https://github.com/SYSTRAN/faster-whisper) para transcribir y alineación forzada wav2vec2 ([WhisperX](https://github.com/m-bain/whisperX)) para los tiempos.
- Un solo trabajo a la vez, con prioridad baja y control de memoria: si falta memoria, el trabajo espera en vez de fallar.
- Horarios configurables (por ejemplo, IA solo de noche) e idioma por artista o carpeta.

**Revisión y control**
- Cada `.lrc` se valida y puntúa; lo dudoso va a Revisión con el motivo.
- Selección múltiple y acciones masivas en Revisión, comparación con el `.lrc` existente y opción de omitir canciones (instrumentales) para no volver a procesarlas.
- Las canciones que parecen instrumentales (por título, género o por la poca voz que encuentra Demucs) van a Revisión en vez de producir una letra inventada.
- Cola persistente en SQLite: sin trabajos duplicados y con recuperación tras reinicios.

**Integraciones (opcionales)**
- Lidarr (o cualquier herramienta que pueda enviar un POST) avisa a Orquestarr cuando importa música, y se revisa solo esa carpeta, sin esperar al siguiente escaneo.
- Aviso a Navidrome, Jellyfin o Plex para que reescaneen la biblioteca cuando la cola termina.
- Escritura opcional de la letra dentro de la etiqueta de letra del archivo (MP3, FLAC, OGG, Opus, M4A, WAV y WMA). Desactivada por defecto; la letra que ya traía el archivo no se reemplaza sin tu confirmación y antes se respalda.
- Publicación en LRCLIB de las letras que Orquestarr sincronizó o transcribió, para compartirlas con todos. No necesita cuenta y no envía nada si LRCLIB ya tiene esa letra sincronizada.

**Interfaz**
- En español e inglés. El idioma se elige para toda la instalación en Configuración, o se toma del navegador. Fechas y números siguen el formato del idioma.

**Seguridad**
- Sin contraseñas por defecto: el administrador se crea con un token de un solo uso que aparece en los logs.
- Contraseñas con scrypt, cookies `HttpOnly`/`SameSite`/`Secure`, protección CSRF y bloqueo ante intentos repetidos.
- Contenedores sin root, con sistema de archivos de solo lectura. El worker de IA no publica puertos y lee la música en solo lectura.

## Requisitos

- Servidor Linux x86_64 (un NAS sirve) con Docker Engine 24+ y Docker Compose v2.
- **RAM:** 8 GB recomendados. El worker de IA está limitado a 5 GB por defecto y usa unos 2 GB por trabajo.
- **Disco:** ~4 GB para las imágenes y ~2–3 GB para los datos (modelos de IA ~1,3 GB, descargados la primera vez que se usan).
- Permiso de escritura en las carpetas de la música, para crear los `.lrc`.

## Instalación rápida

Solo necesitas dos archivos de este repositorio: [`docker-compose.yml`](docker-compose.yml) y [`.env.example`](.env.example). Las imágenes ya compiladas se descargan de GitHub Container Registry.

1. Crea una carpeta para los datos de la aplicación. Debe pertenecer al usuario con el que correrán los contenedores (`PUID:PGID`):
   ```bash
   sudo mkdir -p /ruta/a/orquestarr/datos
   sudo chown 1000:1000 /ruta/a/orquestarr/datos
   ```
2. Copia `docker-compose.yml` y `.env.example` en una carpeta, guarda el segundo como `.env` y ajusta al menos estas variables:
   ```ini
   MUSIC_PATH=/ruta/a/tu/musica
   APP_DATA_PATH=/ruta/a/orquestarr/datos
   PUID=1000
   PGID=1000
   TZ=Europe/Madrid
   ```
3. Arranca:
   ```bash
   docker compose up -d
   ```
   Si usas Portainer, Dockhand u otro gestor de stacks, pega `docker-compose.yml` como stack y el contenido del `.env` como variables.
4. Busca el token de configuración inicial en los logs:
   ```bash
   docker compose logs orquestarr | grep -i "token"
   ```
5. Abre `http://IP_DEL_SERVIDOR:8080`, crea tu usuario administrador con ese token y lanza el primer escaneo desde el **Panel**.

Guía detallada, actualización, aviso desde Lidarr y solución de problemas: [docs/instalacion.md](docs/instalacion.md).
Acceso remoto por HTTPS con Nginx Proxy Manager: [docs/nginx-proxy-manager.md](docs/nginx-proxy-manager.md).
Respaldo y restauración: [docs/respaldo-restauracion.md](docs/respaldo-restauracion.md).

### Variables del `.env`

| Variable | Por defecto | Descripción |
|---|---|---|
| `ORQUESTARR_VERSION` | `0.7.0` | Versión de las imágenes a desplegar |
| `MUSIC_PATH` | — | Biblioteca musical en el servidor |
| `APP_DATA_PATH` | — | Datos de la aplicación: base de datos, modelos, respaldos y logs |
| `PUID` / `PGID` | `1000` | Usuario y grupo con los que corren los contenedores |
| `TZ` | `UTC` | Zona horaria IANA; se usa en los horarios |
| `ORQUESTARR_PORT` | `8080` | Puerto de la interfaz web |
| `ORQUESTARR_BIND` | `0.0.0.0` | `127.0.0.1` para aceptar solo tráfico a través de un proxy local |
| `WORKER_CPUS` / `WORKER_MEM_LIMIT` | `3.0` / `5g` | Límites del worker de IA |
| `BACKEND_CPUS` / `BACKEND_MEM_LIMIT` | `1.0` / `512m` | Límites del backend |
| `COOKIE_SECURE` | `auto` | Cookie `Secure` automática detrás de HTTPS |
| `ORQUESTARR_IMAGE_REPO` | `ghcr.io/chalomadek` | Registro de las imágenes |

El resto de ajustes (intervalo de escaneo, fuentes, umbrales de calidad, modelo de Whisper, horarios, etc.) se cambia desde **Configuración** en la web.

## Cómo está hecho

| Contenedor | Qué hace | Puertos |
|---|---|---|
| `orquestarr` | API (FastAPI), interfaz web (React), cola, planificador y base de datos SQLite. Es el único que escribe en las carpetas de música | `8080` |
| `orquestarr-worker` | Separación de voz, transcripción y alineación; un trabajo a la vez; música en solo lectura | ninguno |

Los dos se comunican por una API interna con token dentro de la red de Docker. No hace falta Redis ni Postgres. Más detalle en [docs/arquitectura.md](docs/arquitectura.md).

## Rendimiento y limitaciones

- **La mayoría de las letras no necesita IA.** Las que ya tienes o están en LRCLIB se resuelven en segundos por canción.
- **La IA es lenta en CPU.** En la máquina de desarrollo (3 núcleos) una canción de 4 minutos tarda unos 4–5 minutos, con un pico de ~2 GB de RAM. En un Intel N100 se estiman 10–15 minutos por canción, pero **no se ha medido**. Por eso existen los horarios: la IA puede avanzar de noche.
- **Precisión con canto real no validada a fondo.** Con coros, efectos o voces muy procesadas, la transcripción y la alineación fallan más. El umbral de guardado automático es conservador y lo dudoso va a Revisión.
- **Idiomas.** La alineación se probó en español e inglés. Otros idiomas dependen de que exista un modelo de alineación para ellos; si no, el resultado va a Revisión.
- **Traducción al inglés:** puede tener errores; se agradecen correcciones. Los registros del servidor (logs) siguen en español, y los eventos del Historial anteriores a la 0.7.0 se muestran en el idioma en que se guardaron.
- **Enhanced LRC** (tiempos por palabra) todavía no se exporta, aunque los tiempos se guardan.

## Desarrollo

```
backend/    FastAPI, migraciones SQL y pruebas
worker/     separación, transcripción y alineación, y pruebas
frontend/   React + TypeScript + Vite
docker/     Dockerfiles
scripts/    run-tests.sh, backup.sh, init.sh
docs/       instalación, proxy, respaldo y arquitectura (en inglés en docs/en)
```

Las pruebas se ejecutan dentro de las mismas imágenes Docker que producción:

```bash
sh scripts/run-tests.sh
```

Hay 171 pruebas del backend y 11 del worker. Los servicios externos como LRCLIB se simulan, así que las pruebas no hacen llamadas reales. Para compilar las imágenes en local, usa `docker-compose.build.yml`. Los cambios de cada versión están en el [CHANGELOG](CHANGELOG.md).

Los textos de la interfaz están en `frontend/src/i18n/` (`es.ts` y `en.ts`; TypeScript comprueba que ambos tengan las mismas claves) y los mensajes del servidor en `backend/app/i18n/` (`es.json` y `en.json`).

Herramientas de administración (restablecer contraseña, desbloquear, respaldo, restauración):

```bash
docker compose exec orquestarr python -m app.cli <comando>
```

Comandos: `reset-password <usuario>`, `unlock`, `setup-token`, `backup`, `restore <archivo>`, `migrate`.

## Agradecimientos

Orquestarr se apoya en el trabajo de otros proyectos libres, entre ellos:

- [LRCLIB](https://lrclib.net), la base de datos abierta de letras sincronizadas.
- [Faster-Whisper](https://github.com/SYSTRAN/faster-whisper), [Demucs](https://github.com/adefossez/demucs) y [WhisperX](https://github.com/m-bain/whisperX) para la IA.
- [Mutagen](https://github.com/quodlibet/mutagen) para leer etiquetas, [FastAPI](https://fastapi.tiangolo.com) y [React](https://react.dev).
- [LRCGET](https://github.com/tranxuanthang/lrcget), referencia para la publicación en LRCLIB.

## Licencia

Orquestarr es software libre: puedes usarlo, estudiarlo, modificarlo y redistribuirlo bajo los términos de la [GNU Affero General Public License](LICENSE), versión 3 o (a tu elección) cualquier versión posterior (`AGPL-3.0-or-later`).

En resumen, si distribuyes Orquestarr o una versión modificada, o la ofreces a otras personas a través de una red (por ejemplo, como servicio web), debes poner a su disposición el código fuente completo bajo la misma licencia. Este resumen no sustituye al texto de la licencia.

Orquestarr se distribuye SIN NINGUNA GARANTÍA, ni siquiera la implícita de COMERCIABILIDAD o IDONEIDAD PARA UN PROPÓSITO PARTICULAR. Consulta el archivo [LICENSE](LICENSE) para más detalles.

Las dependencias y los modelos de IA que se descargan al usarse tienen sus propias licencias.
