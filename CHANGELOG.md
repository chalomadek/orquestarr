# Cambios

## Pendiente para la próxima versión

- **Publicar en LRCLIB las letras que genera Orquestarr** (transcritas o sincronizadas con IA). No requiere API key: `POST /api/publish` es anónimo y exige un `X-Publish-Token` de un solo uso, que se obtiene con `POST /api/request-challenge` (caduca en 5 min) y resolviendo una prueba de trabajo (ver lrclib.net/docs y el solver de LRCGET). El endpoint está marcado como experimental.
  - Desactivado por defecto; se activa en Configuración.
  - Solo letras sincronizadas generadas por la app y aprobadas en Revisión (o guardadas automáticamente con calidad alta). Nunca lo que vino de LRCLIB ni `.lrc` preexistentes.
  - Antes de publicar, consultar LRCLIB y no enviar si ya existe letra sincronizada para esa duración (±2 s): publicar crea una nueva revisión que pasa a ser la vigente.
  - Campos obligatorios: título, artista, álbum y duración. User-Agent identificando la app.
  - Botón «Publicar en LRCLIB» en Revisión y en el detalle de la canción, con opción de publicación automática; prueba de trabajo en segundo plano; respetar `Retry-After`/429.
  - Registro de lo publicado (fecha, id) para no repetir envíos.

## 0.3.1

- **Corrección: error al transcribir** («Resource 'punkt_tab' not found … Refused, writable by other accounts»). El tokenizador de frases de NLTK que usa la alineación ahora va incluido en la imagen del worker, en solo lectura, en vez de descargarse en la carpeta de datos: NLTK 3.10 se niega a cargarlo si esa carpeta es escribible por el grupo u otros usuarios, algo habitual en carpetas compartidas de un NAS. La carpeta `models/nltk` de los datos ya no se usa y puede borrarse.

## 0.3.0

- **Horarios** (Configuración → Horarios): franjas por día para la IA (transcribir y sincronizar) y para los escaneos automáticos. Las franjas pueden cruzar la medianoche y usan la zona `TZ` del `.env`. Fuera de horario no empieza ningún trabajo de IA; el que esté en curso termina. Opcionalmente, los reprocesos manuales de una sola canción se ejecutan a cualquier hora. La búsqueda en LRCLIB y el escaneo manual no se limitan.
- **Estimaciones medidas**: el tiempo de IA se calcula con la mediana de los últimos trabajos terminados en el propio NAS (segundos de proceso / segundos de audio, por tipo). Hasta tener 3 mediciones se muestra un rango inicial y se indica. Procesamiento muestra el trabajo restante y la hora estimada de fin respetando el horario; el diálogo de acciones masivas también.
- **Aviso al servidor multimedia** (Navidrome, Jellyfin o Plex): un único reescaneo cuando la cola queda vacía y se escribió al menos un `.lrc` nuevo. Incluye «Probar conexión». El secreto nunca se devuelve por la API ni aparece en el historial.
- **Biblioteca**: orden haciendo clic en la cabecera (ascendente/descendente); filtros rápidos por estado («Sin letra sincronizada», «Solo texto», «En revisión»…); vistas **Artistas** y **Álbumes** con cobertura de letras, selección de artistas o álbumes completos para las acciones masivas, y clic para ver sus canciones. El orden ya no separa las palabras con tilde (Ángeles junto a Ana).
- **Idioma por artista o carpeta** (Configuración o Biblioteca → Artistas): el idioma indicado se pasa al worker para transcribir y alinear. La regla de artista prevalece sobre la de carpeta, y entre carpetas gana la más específica.
- **Revisión**: desplazar los tiempos una cantidad cualquiera a todas las líneas o desde una línea en adelante, y atajos de teclado (Espacio, ←/→, M, [ ], Ctrl+Enter, J/K, ?).

## 0.2.0

- Biblioteca: filtros por título, artista y álbum escribiendo en la cabecera de cada columna (se combinan con la búsqueda general y los filtros de estado, origen y formato).
- Selección masiva: casilla de página, «Seleccionar todas / filtradas (N)» y aviso para pasar de la página a todas las canciones que coinciden. En ese modo se pueden desmarcar canciones sueltas.
- Buscar letras, sincronizar, transcribir o cancelar sobre toda la selección, con confirmación previa que indica cuántas canciones se verán afectadas, cuántas ya tienen trabajo activo y el audio total. Para transcripción se muestra una estimación orientativa de tiempo (no medida en el N100).
- API: `GET /api/tracks` acepta `title`, `artist` y `album`; `POST /api/tracks/actions` acepta `filter` y `exclude_ids`; nuevo `POST /api/tracks/actions/preview`.

## 0.1.0

- Versión inicial.
