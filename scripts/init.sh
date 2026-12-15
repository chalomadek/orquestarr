#!/usr/bin/env sh
# Inicialización OPCIONAL de Orquestarr en el NAS (por SSH). Equivale a crear las
# carpetas a mano; no es necesaria si usted ya creó APP_DATA_PATH con el propietario correcto.
# - Crea .env a partir de .env.example si no existe.
# - Crea la estructura de /data en APP_DATA_PATH con el propietario PUID:PGID.
# - Comprueba que MUSIC_PATH exista y sea accesible.
# Uso:  sh scripts/init.sh        (ejecutar desde la carpeta del proyecto)
set -eu

cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Se creó .env a partir de .env.example. Edítelo (MUSIC_PATH, APP_DATA_PATH, PUID, PGID) y vuelva a ejecutar este script."
  exit 0
fi

# Leer solo las variables necesarias (sin ejecutar .env como script)
get() { grep -E "^$1=" .env | tail -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'; }
MUSIC_PATH=$(get MUSIC_PATH)
APP_DATA_PATH=$(get APP_DATA_PATH)
PUID=$(get PUID); PUID=${PUID:-1000}
PGID=$(get PGID); PGID=${PGID:-1000}

case "$MUSIC_PATH" in ""|/ruta/real/*) echo "ERROR: defina MUSIC_PATH en .env"; exit 1;; esac
case "$APP_DATA_PATH" in ""|/ruta/real/*) echo "ERROR: defina APP_DATA_PATH en .env"; exit 1;; esac

if [ ! -d "$MUSIC_PATH" ]; then
  echo "ERROR: MUSIC_PATH ($MUSIC_PATH) no existe"; exit 1
fi

for d in config database models temp logs backups; do
  mkdir -p "$APP_DATA_PATH/$d"
done
if [ "$(id -u)" = "0" ]; then
  chown -R "$PUID:$PGID" "$APP_DATA_PATH"
else
  echo "Aviso: no se ejecuta como root; verifique que $APP_DATA_PATH pertenezca a $PUID:$PGID"
fi
chmod 750 "$APP_DATA_PATH/config"

echo "Estructura creada en $APP_DATA_PATH:"
ls -la "$APP_DATA_PATH"

# Comprobación de permisos de la biblioteca (el backend debe poder crear .lrc)
owner=$(stat -c '%u:%g' "$MUSIC_PATH" 2>/dev/null || echo "?")
echo "Propietario de MUSIC_PATH: $owner (contenedores corren como $PUID:$PGID)"
echo "Listo. Siguiente paso: docker compose up -d (o despliegue el stack en su gestor de stacks)"
