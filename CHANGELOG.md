# Cambios

## 0.8.0

- **Aviso de importación desde Lidarr** (Configuración → Integraciones; desactivado por defecto). Lidarr, o cualquier herramienta que pueda enviar un POST, avisa cuando importa, actualiza o renombra música, y Orquestarr revisa solo esa carpeta unos segundos después, sin esperar al escaneo periódico. Sus canciones nuevas o cambiadas pasan a buscar letra.
  - Dirección `POST /api/hooks/import`, protegida con una clave propia que se muestra, copia y regenera en la misma tarjeta (en Lidarr va como contraseña; también se acepta la cabecera `X-Api-Key`). Tras 10 claves incorrectas en 10 minutos desde una IP, responde 429 durante un rato.
  - Si la otra aplicación ve la música en otra ruta (por ejemplo `/data/music`), se configura en «Ruta de la biblioteca en la otra aplicación». Las rutas fuera de la biblioteca se ignoran y quedan en el Historial.
  - Los avisos que llegan juntos se agrupan. Un aviso nunca marca como eliminadas canciones de otras carpetas.
- **Detección de instrumentales.** Las canciones que parecen instrumentales van a Revisión en vez de producir una letra inventada; nunca se omiten solas.
  - Antes de la IA, si no se encontró letra: el título contiene una palabra de la lista (`instrumental`, `karaoke`, `off vocal`…) o el género está en la lista (`Instrumental`, `Classical`, `Ambient`). Ambas listas se editan en Configuración → Inteligencia artificial, donde también se puede desactivar.
  - Después de separar la voz con Demucs: si la voz queda más de 30 dB por debajo de la mezcla y aparece en menos del 2 % del audio. Estos umbrales no se han ajustado todavía con música real; las medidas se guardan en el detalle del trabajo.
  - «Re-transcribir», desde Revisión o como acción masiva, se salta la comprobación.
- **Letra dentro del archivo de audio** (Configuración → Biblioteca y escaneo; **desactivado por defecto**). Cada `.lrc` guardado se escribe además en la etiqueta de letra del archivo, la que leen Navidrome, Jellyfin y Plex: MP3 y WAV (USLT), FLAC, OGG y Opus (`LYRICS`), M4A (`©lyr`) y WMA (`WM/Lyrics`). El `.lrc` se mantiene. El AAC sin contenedor no admite etiquetas y se omite.
  - Solo cambia esa etiqueta: se escribe en una copia oculta en la misma carpeta, se comprueba que la etiqueta se lee bien y que la duración no cambió, y solo entonces la copia reemplaza al original. Si algo falla, el original no se toca. Al reemplazarlo puede cambiar el inodo del archivo.
  - Si el archivo ya trae una letra que no escribió Orquestarr, espera confirmación («Reemplazar» en el detalle de la canción o «Reemplazar todas» en Configuración), y antes de reemplazarla se guarda en `/data/backups/embedded/`. «Restaurar la anterior» la vuelve a poner; si no había ninguna, «Quitar del archivo» quita la de Orquestarr.
  - Para las canciones que ya tenían `.lrc`: «Escribir en las ya guardadas…» en Configuración o la acción masiva «Escribir letra en el archivo» en Biblioteca. Se procesa de a una en segundo plano, y el escáner no vuelve a procesar los archivos modificados así.
- **Guías en inglés** en `docs/en/` (instalación, acceso remoto, respaldo y arquitectura), con las versiones en español donde estaban. Las guías incluyen las funciones nuevas.
- Corregido: en los campos de listas de Configuración (palabras omitidas, formatos…), la coma desaparecía al escribirla.
- Pruebas nuevas con archivos generados: aviso de importación (clave, bloqueo, carpeta limitada, renombrados, rutas de Lidarr), detección de instrumentales y escritura de letras en los siete formatos, comprobando que el audio decodificado no cambia, que no quedan temporales y que un fallo deja el original intacto.

## 0.7.0

- **Interfaz en español e inglés.** Nuevo ajuste «Idioma de la interfaz» en Configuración → General: Automático (idioma del navegador), Español o English. Es global para toda la instalación; al guardarlo, la página se recarga en el nuevo idioma.
  - Se traduce todo lo que se ve en la web, incluidos los mensajes del servidor: errores, motivos de Revisión, detalle de los trabajos, pausas de las fuentes de letras y eventos del Historial. Esos mensajes se guardan como claves y se muestran en el idioma de cada petición, así que cambiar de idioma también cambia los eventos ya registrados desde esta versión. Los eventos anteriores a la 0.7.0 se muestran tal como se guardaron (en español).
  - Fechas, horas y números siguen el formato del idioma (por ejemplo, `0,85` y `18/12/26 20:35` en español; `0.85` y `12/18/26 8:35 PM` en inglés).
  - Los registros del servidor (logs) siguen en español, salvo el aviso del token de configuración inicial, que aparece en ambos idiomas. La herramienta `app.cli` responde en el idioma configurado, o en el del sistema si es «Automático».
- **Configuración por secciones**: General, Biblioteca y escaneo, Fuentes de letras, Inteligencia artificial, Horarios y recursos, Integraciones y Sistema, con un menú lateral (una lista desplegable en el móvil) y una dirección propia para cada sección (`#/settings/ai`, etc.).
  - Los cambios sin guardar se conservan al pasar de una sección a otra; cada sección con cambios lleva un punto, y hay un botón «Descartar». Al salir de Configuración o cerrar la pestaña con cambios pendientes se pide confirmación.
  - Al guardar solo se envían los ajustes modificados, así que el Historial registra exactamente qué cambió (antes listaba todos los ajustes).
- **README en inglés** (`README.md`), con la versión en español en `README.es.md`. Capturas nuevas con la interfaz en inglés.
- Pruebas nuevas: las claves de los mensajes del servidor existen en ambos idiomas con los mismos parámetros, toda clave usada en el código del backend y del worker existe, y la API responde en el idioma pedido. En la web, TypeScript comprueba que `en.ts` tenga las mismas claves que `es.ts`.

## 0.6.0

- **Publicar en LRCLIB** (Configuración → «Publicar en LRCLIB»; desactivado por defecto). Comparte con LRCLIB las letras sincronizadas que generó Orquestarr, para que otros las encuentren. No requiere cuenta ni clave.
  - Solo se envían las letras guardadas que la IA alineó o transcribió, o sus correcciones hechas en Revisión. Nunca lo que vino de LRCLIB u otras fuentes, ni `.lrc` o letras incrustadas previas.
  - Las guardadas sin revisión necesitan una calidad mínima (0,85 por defecto); las aprobadas en Revisión, no.
  - Exige título, artista, álbum y duración. Antes de enviar se consulta LRCLIB: si ya tiene letra sincronizada (o la marca como instrumental) para esa canción y duración (±2 s), no se envía.
  - Formas de publicar: automáticamente al guardar (opción aparte), con la casilla «Publicar en LRCLIB al guardar» en Revisión, con el botón del detalle de la canción en Biblioteca, o «Publicar las ya guardadas…» en Configuración.
  - Se publica de a una en segundo plano. La prueba de trabajo de LRCLIB se resuelve en un proceso aparte con prioridad baja (de segundos a un minuto de CPU por canción). Se respetan los avisos de espera (429/503, `Retry-After`) y los errores de red se reintentan hasta 5 veces.
  - Registro de cada envío (en cola, publicada, no enviada y por qué, error) en Configuración, en el detalle de la canción y en el Historial. Una letra ya publicada no se vuelve a enviar; las que están en cola se pueden quitar.
  - El endpoint de publicación de LRCLIB está marcado como experimental por LRCLIB. Lo publicado es público y no se puede retirar desde Orquestarr.

## 0.5.0

- **Revisión con selección múltiple**: casillas por canción y «Seleccionar todas» (de la página), con las mismas acciones que tiene una canción: Aprobar y guardar, Buscar de nuevo, Re-sincronizar, Re-transcribir, Omitir y Descartar. Cada acción pide confirmación y al final indica cuántas se saltaron y por qué. «Aprobar y guardar» en lote **nunca reemplaza un `.lrc` existente**: esas canciones se saltan y quedan en Revisión para compararlas una por una.
- **Comparar con el `.lrc` existente**: si la canción ya tiene un `.lrc`, Revisión muestra las dos versiones lado a lado, con las líneas distintas y los tiempos movidos (≥ 0,3 s) resaltados; la línea que suena se marca en ambas y un clic en una línea la reproduce. Botones «Quedarme con la existente» (descarta la nueva; el archivo no se toca), «Editar la nueva» y «Usar la nueva» (confirma y guarda antes una copia del original en `/data/backups/lrc/`).
- **Omitir (instrumental)** reemplaza «Es instrumental»: la canción no se vuelve a buscar ni transcribir, aunque cambie el archivo o se elija en otra acción masiva; sus trabajos activos se cancelan. Disponible en Revisión, en el detalle de cada canción y como acción masiva en Biblioteca, con el filtro «Omitidas» y la acción «Quitar omisión» para deshacerlo. Las canciones marcadas a mano como instrumentales en versiones anteriores pasan a omitidas.
- **Corrección importante**: desde la 0.1.0, el editor de Revisión dejaba la marca de tiempo dentro del texto de cada línea y, al guardar, cada línea quedaba **duplicada** en el `.lrc`. Ahora se lee bien, y además el guardado elimina las líneas repetidas exactas (mismo tiempo y texto). Para los `.lrc` ya afectados hay una herramienta nueva en Configuración, «Reparar .lrc con líneas duplicadas»: busca los archivos con líneas repetidas exactas (buscar no modifica nada), marca por defecto los guardados desde Revisión y solo reescribe los que usted marque y confirme, quitando únicamente las líneas repetidas y guardando antes una copia de cada original en `/data/backups/lrc/`.

## 0.4.0

- **Más fuentes de letras** (Configuración → Fuentes de letras), todas desactivadas por defecto, con interruptor, orden, clave cuando corresponde, botón «Probar» y pausa automática con motivo visible:
  - **Megalobiz**: API pública y gratuita de letras sincronizadas (megalobiz.com/developers). Clave opcional que sube los límites. Probada contra el servicio real.
  - **NetEase Cloud Music**: API no oficial, sin clave ni cookies. Limpia los créditos en chino y la puntuación de ancho completo. Probada contra el servicio real.
  - **Musixmatch**: solo con la clave de la API oficial. Las sincronizadas requieren un plan de pago; las letras recortadas del plan gratuito se descartan. Probada solo con respuestas simuladas (sin clave real).
  - No se incluyen Genius (bloquea las descargas automáticas con Cloudflare) ni el modo no oficial de Musixmatch (exige hacerse pasar por su aplicación).
- **Búsqueda más amplia en LRCLIB y las demás fuentes**: también con el título limpio (sin «Remastered», «Live», «feat.»…), con el artista principal y con texto libre. La puntuación sigue comparando con las etiquetas originales.
- **`.txt` junto a la canción** como letra sin sincronizar (se puede desactivar).
- Una letra sincronizada de cualquier fuente gana a una sin sincronizar; si una fuente falla de forma transitoria, la búsqueda se reintenta más tarde en vez de pasar directo a la IA.
- **«Buscar letras» cancela las transcripciones pendientes** (aún sin empezar) de las canciones elegidas, para buscar antes la letra; si no aparece, vuelven a la cola de IA. Nuevo filtro rápido «Sin letra o por transcribir» y resumen por fuente de la última búsqueda masiva en Procesamiento.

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
