# Cambios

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
