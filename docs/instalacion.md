# Instalación y actualización por SSH (CLI)

*English: [en/installation.md](en/installation.md)*

> Con un gestor de stacks (Portainer, Dockhand…) el proceso es el mismo: pegue `docker-compose.yml` como stack y el contenido de `.env.example`, con sus valores, como variables. Esta guía lo hace por SSH con `docker compose`.

## Requisitos

- NAS o servidor Linux x86_64 con Docker Engine 24 o superior y Docker Compose v2.
- Espacio libre:
  - ~4 GB para las imágenes (en el disco de Docker);
  - ~2–3 GB en `APP_DATA_PATH`, para los modelos de IA (~1,3 GB) y la base de datos.
- Conexión a Internet: para LRCLIB y para descargar los modelos la primera vez que se usa la IA.
- Si las imágenes de GHCR son privadas (por ejemplo, en un fork propio), un token *classic* con `read:packages`.

## Instalación paso a paso

Solo se necesitan dos archivos del repositorio: `docker-compose.yml` y `.env.example`.

1. Cree las carpetas. La de datos debe pertenecer al usuario con el que correrán los contenedores:
   ```bash
   id su_usuario                                  # uid = PUID, gid = PGID
   sudo mkdir -p /ruta/a/orquestarr/datos
   sudo chown 1000:1000 /ruta/a/orquestarr/datos   # use el uid:gid obtenidos arriba
   ```
   Opcional: `sudo sh scripts/init.sh` hace lo mismo y además comprueba las rutas, si tiene el repositorio en el NAS.
2. Copie los archivos a una carpeta del stack, por ejemplo `/ruta/a/orquestarr`:
   - `docker-compose.yml`
   - `.env.example`, guardado como **`.env`**
3. Edite `.env`:
   - `MUSIC_PATH`: ruta real de la biblioteca musical.
   - `APP_DATA_PATH`: la carpeta de datos del paso 1.
   - `PUID` y `PGID`: el usuario dueño de la música. Necesita leer la música, poder crear archivos `.lrc` en sus carpetas y escribir en `APP_DATA_PATH`.
   - `ORQUESTARR_VERSION`: la versión publicada que quiere usar.
4. Solo si las imágenes son privadas: inicie sesión en GHCR una vez, con su usuario de GitHub y el token:
   ```bash
   docker login ghcr.io
   ```
5. Arranque:
   ```bash
   cd /ruta/a/orquestarr
   docker compose up -d
   ```
6. Obtenga el token de configuración inicial:
   ```bash
   docker compose logs orquestarr | grep -i "token"
   ```
   También está en `APP_DATA_PATH/config/setup.token` (permisos 0600).
7. Abra `http://IP_DEL_NAS:8080` y cree la cuenta de administrador con ese token. El token se invalida al usarlo. No existe ninguna contraseña por defecto.
8. En **Configuración**, revise el intervalo de escaneo y los umbrales. Después, desde el **Panel**, lance el primer escaneo.

Para comprobar el estado:
```bash
docker compose ps
```
Los dos servicios deben aparecer como `healthy`. El worker no publica ningún puerto.

## Avisar a Orquestarr cuando Lidarr importa música (opcional)

Sin esto, la música nueva se detecta en el siguiente escaneo programado. Con el aviso, Orquestarr revisa solo la carpeta del álbum importado unos segundos después.

1. En **Configuración → Integraciones**, active *Recibir avisos de importación (Lidarr u otras herramientas)* y guarde. Copie la URL y la clave que aparecen en esa tarjeta.
2. En Lidarr: **Settings → Connect → + → Webhook**.
   - Triggers: *On Release Import*, *On Upgrade*, *On Rename* y *On Track Retag* (y, si quiere, *On Album Delete* y *On Artist Delete*).
   - URL: la que copió, por ejemplo `http://IP_DEL_NAS:8080/api/hooks/import`.
   - Method: `POST`.
   - Username: cualquiera. Password: la clave.
3. Pulse **Test**. En **Historial** debe aparecer "Aviso de prueba recibido desde…".

Si Lidarr ve la música en otra ruta que Orquestarr (por ejemplo `/data/music` en lugar de `/music`), escriba esa ruta en *Ruta de la biblioteca en la otra aplicación*. Otras herramientas pueden enviar `{"path": "/ruta/del/album"}` o `{"paths": [...]}` con la clave en la cabecera `X-Api-Key`.

Tras 10 claves incorrectas en 10 minutos desde una misma IP, el aviso responde 429 durante un rato. Si la clave se filtra, regenérela en la misma tarjeta.

## Actualización

```bash
cd /ruta/a/orquestarr
# 1) Respaldo previo (recomendado)
docker compose exec orquestarr python -m app.cli backup
# 2) Cambie ORQUESTARR_VERSION en .env a la nueva etiqueta
#    (y reemplace docker-compose.yml si la versión nueva lo modifica)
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
| Lidarr: "Unauthorized" al probar el webhook | Clave mal copiada o aviso desactivado | Revisar **Configuración → Integraciones**; la clave va en *Password* |
| El aviso llega pero no se revisa nada | Lidarr usa otra ruta para la música | Escribir su ruta en *Ruta de la biblioteca en la otra aplicación*; en **Historial** se ve la ruta ignorada |
