#!/usr/bin/env sh
# Ejecuta las pruebas automatizadas dentro de las imágenes Docker (mismas versiones que producción).
# No necesita .env ni toca la biblioteca: usa contenedores efímeros sin volúmenes.
# Uso:  sh scripts/run-tests.sh
set -eu
cd "$(dirname "$0")/.."
TAG=test

echo "== Construyendo imágenes"
docker build -q -f docker/backend.Dockerfile -t orquestarr:$TAG .
docker build -q -f docker/worker.Dockerfile -t orquestarr-worker:$TAG .

echo "== Pruebas del backend (pytest)"
docker run --rm -u 0 --entrypoint sh orquestarr:$TAG -c \
  "pip install -q --no-cache-dir -r requirements-dev.lock && python -m pytest -q -p no:cacheprovider tests"

echo "== Pruebas unitarias del worker (pytest)"
docker run --rm -u 0 --entrypoint sh orquestarr-worker:$TAG -c \
  "pip install -q --no-cache-dir pytest==9.2.0 && python -m pytest -q -p no:cacheprovider tests"

echo "Todas las pruebas finalizaron correctamente."
