# Instalación y actualización (CLI)

> Si va a desplegar desde **Dockhand**, siga [dockhand.md](dockhand.md). Esta guía es para instalar por SSH con `docker compose`.

## Requisitos

- NAS o servidor Linux x86_64 con Docker Engine 24+ y Docker Compose v2 (en UGOS: Docker desde el App Center, o acceso SSH).
- ~4 GB libres en `APP_DATA_PATH`: imágenes (~3,5 GB en total), modelos de IA (~1,3 GB) y base de datos.
- Conexión a Internet en la primera ejecución de IA (descarga de modelos) y para LRCLIB.

## Instalación paso a paso

1. Copie la carpeta del proyecto al NAS, por ejemplo `/volume1/docker/orquestarr`, y entre en ella por SSH.
2. Cree el archivo de configuración:
   ```bash
   cp .env.example .env
   ```
3. Edite `.env`:
   - `MUSIC_PATH`: ruta real de la biblioteca musical en el host.
   - `APP_DATA_PATH`: carpeta de datos persistentes, por ejemplo `/volume1/docker/orquestarr-data`.
   - `PUID` y `PGID`: usuario dueño de la música. Se obtienen con `id <usuario>`. Ese usuario necesita lectura en la música, permiso para crear archivos `.lrc` en sus carpetas y escritura en `APP_DATA_PATH`.
4. Inicie sesión en GHCR (las imágenes son privadas) con su usuario de GitHub y un token classic con `read:packages`:
   ```bash
   docker login ghcr.io
   ```
5. Arranque:
   ```bash
   docker compose up -d
   ```
   Compose descarga las imágenes de la versión indicada en `ORQUESTARR_VERSION`. Si no puede descargarlas, las compila localmente; esa compilación tarda bastante en un N100. El servicio `orquestarr-init` crea las subcarpetas de `APP_DATA_PATH` con el propietario `PUID:PGID` y termina. Opcionalmente, `sudo sh scripts/init.sh` hace lo mismo de antemano y además comprueba las rutas.
6. Obtenga el token de configuración inicial:
   ```bash
   docker compose logs orquestarr | grep -i "token"
   ```
   También está en `APP_DATA_PATH/config/setup.token` (permisos 0600).
7. Abra `http://IP_DEL_NAS:8080` y cree la cuenta de administrador con ese token. El token se invalida al usarlo. No existe ninguna contraseña por defecto.
8. En **Ajustes**, revise el intervalo de escaneo y los umbrales. Después, desde el **Panel**, lance el primer escaneo.

Para comprobar el estado:
```bash
docker compose ps
```
Los dos servicios deben aparecer como `healthy`. El worker no publica ningún puerto.

## Actualización

```bash
cd /volume1/docker/orquestarr
# 1) Respaldo previo (recomendado)
sh scripts/backup.sh /volume1/backups/orquestarr
# 2) Actualice el código y elija la versión
git pull
#    (y cambie ORQUESTARR_VERSION en .env a la nueva etiqueta)
# 3) Descargue y reinicie
docker compose pull
docker compose up -d
```

- Las migraciones de la base de datos se aplican solas al arrancar (tabla `schema_migrations`).
- Los trabajos que estaban en curso se recuperan y se reintentan; no se duplican.
- Los modelos ya descargados en `/data/models` se reutilizan.

## Desinstalación

```bash
docker compose down
```
Así se detienen y eliminan los contenedores. Los archivos `.lrc` creados quedan junto a la música. `APP_DATA_PATH` se puede borrar a mano si ya no se necesita.

## Recuperar el acceso

```bash
docker compose exec orquestarr python -m app.cli reset-password <usuario>
```
El comando pide la nueva contraseña y cierra todas las sesiones.
```bash
docker compose exec orquestarr python -m app.cli unlock
```
Este elimina los bloqueos por intentos fallidos.

## Solución de problemas

| Síntoma | Causa probable | Solución |
|---|---|---|
| `Permission denied` en `/data` | `APP_DATA_PATH` no pertenece a `PUID:PGID` | `sudo chown -R PUID:PGID APP_DATA_PATH` |
| Pistas en estado "error" con "no se pudo escribir" | El usuario no puede crear archivos en la carpeta del álbum | Dar permiso de escritura en carpetas (no hace falta en los audios) |
| El worker no toma trabajos | Memoria libre por debajo de `min_free_memory_mb` | Revisar el Panel; bajar el umbral o liberar RAM |
| La primera transcripción tarda mucho | Descarga de modelos (~1,3 GB) | Esperar; solo ocurre la primera vez |
| `unhealthy` en el backend | Error al arrancar | `docker compose logs orquestarr` |
