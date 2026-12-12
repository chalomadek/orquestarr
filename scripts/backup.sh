#!/usr/bin/env sh
# Respaldo completo de Orquestarr (base de datos consistente + configuración).
# Los modelos (/data/models) no se incluyen: se vuelven a descargar si faltan.
# Uso:  sh scripts/backup.sh /ruta/destino
set -eu
cd "$(dirname "$0")/.."
DEST=${1:?Indique la carpeta destino}
get() { grep -E "^$1=" .env | tail -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'; }
APP_DATA_PATH=$(get APP_DATA_PATH)

# 1. Copia consistente de SQLite mediante la API de backup (con el servicio en marcha)
docker compose exec -T orquestarr python -m app.cli backup
LATEST=$(ls -1t "$APP_DATA_PATH"/backups/orquestarr-*.db | head -n1)

# 2. Empaquetar respaldo de BD + configuración + copias de .lrc reemplazados
STAMP=$(date +%Y%m%d-%H%M%S)
mkdir -p "$DEST"
tar -czf "$DEST/orquestarr-$STAMP.tar.gz" -C "$APP_DATA_PATH" \
  "backups/$(basename "$LATEST")" config $( [ -d "$APP_DATA_PATH/backups/lrc" ] && echo backups/lrc )
echo "Respaldo creado: $DEST/orquestarr-$STAMP.tar.gz"
