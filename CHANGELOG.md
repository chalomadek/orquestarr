# Cambios

## 0.2.0

- Biblioteca: filtros por título, artista y álbum escribiendo en la cabecera de cada columna (se combinan con la búsqueda general y los filtros de estado, origen y formato).
- Selección masiva: casilla de página, «Seleccionar todas / filtradas (N)» y aviso para pasar de la página a todas las canciones que coinciden. En ese modo se pueden desmarcar canciones sueltas.
- Buscar letras, sincronizar, transcribir o cancelar sobre toda la selección, con confirmación previa que indica cuántas canciones se verán afectadas, cuántas ya tienen trabajo activo y el audio total. Para transcripción se muestra una estimación orientativa de tiempo (no medida en el N100).
- API: `GET /api/tracks` acepta `title`, `artist` y `album`; `POST /api/tracks/actions` acepta `filter` y `exclude_ids`; nuevo `POST /api/tracks/actions/preview`.

## 0.1.0

- Versión inicial.
