# Instalación en el NAS con Dockhand (stack pegado)

La instalación consiste en pegar dos textos en un stack de Dockhand: [docker-compose.yml](../docker-compose.yml) y [.env.example](../.env.example), este último con sus valores. No hace falta clonar el repositorio ni compilar nada en el NAS. Las imágenes se descargan ya compiladas de GitHub Container Registry (GHCR); las publica GitHub Actions cada vez que se crea un tag de versión.

```
PC: git tag vX.Y.Z + push ──► GitHub Actions ──► pruebas ──► ghcr.io/chalomadek/orquestarr[-worker]:X.Y.Z
                                                                       │
NAS: Dockhand (stack con compose + .env pegados) ── docker compose up ◄┘ (pull con token read:packages)
```

## 1. Registro GHCR en Dockhand (una sola vez)

En **Settings → Registries**, añada:
- **URL:** `ghcr.io`
- **Usuario:** `chalomadek`
- **Contraseña:** un token *classic* de GitHub con permiso `read:packages`

Este paso ya está hecho. Si el token caduca, actualícelo aquí.

## 2. Crear las carpetas en el NAS

Cree dos carpetas, por SSH o desde el gestor de archivos de UGOS:

| Carpeta | Ejemplo | Requisito |
|---|---|---|
| Datos de la app (`APP_DATA_PATH`) | `/volume1/docker/orquestarr` | Debe pertenecer al usuario `PUID:PGID`, o ese usuario debe poder escribir en ella. Puede estar vacía: la app crea dentro `config/`, `database/`, `models/`, `temp/`, `logs/` y `backups/` |
| Música (`MUSIC_PATH`) | `/volume1/Musica` | Ya existe. El usuario `PUID` debe poder leer y **crear archivos** en sus carpetas para escribir los `.lrc`. Los audios no se modifican nunca |

Por SSH, por ejemplo:
```bash
id su_usuario                                   # muestra uid (PUID) y gid (PGID)
sudo mkdir -p /volume1/docker/orquestarr
sudo chown 1000:10 /volume1/docker/orquestarr   # use el uid:gid obtenidos arriba
```

Use como `PUID:PGID` el mismo usuario dueño de la música. Así puede crear los `.lrc` sin cambiar permisos en la biblioteca.

## 3. Crear el stack

1. **Stacks → Create**, con el nombre `orquestarr`.
2. **Compose:** pegue el contenido completo de [docker-compose.yml](../docker-compose.yml) sin modificarlo.
3. **Variables de entorno (.env):** pegue el contenido de [.env.example](../.env.example) y ajuste los valores:
   ```env
   MUSIC_PATH=/volume1/Musica
   APP_DATA_PATH=/volume1/docker/orquestarr
   PUID=1000
   PGID=10
   ORQUESTARR_VERSION=0.4.0
   ```
   Opcionalmente, ajuste también `ORQUESTARR_PORT` (8080 por defecto) y los límites `WORKER_CPUS` / `WORKER_MEM_LIMIT` si el NAS ejecuta otros servicios pesados.
4. Pulse **Deploy**. Dockhand descarga dos imágenes: el backend (~230 MB comprimido, ~0,9 GB en disco) y el worker (~2,9 GB en disco).
5. Espere a que el stack se vea así:
   - `orquestarr`: *healthy*, en unos 30 s.
   - `orquestarr-worker`: *healthy*. No publica puertos, a propósito.

## 4. Primer acceso

1. Abra los **logs** del contenedor `orquestarr` en Dockhand y busque la línea `Token de un solo uso: ...`. El token también está en `APP_DATA_PATH/config/setup.token`.
2. Entre en `http://IP_DEL_NAS:8080` y cree el administrador con ese token. El token deja de servir en cuanto se usa. No hay contraseñas por defecto.
3. En el **Panel**, lance el primer escaneo.

La primera canción que necesite IA descargará además ~1,3 GB de modelos a `APP_DATA_PATH/models`. Esa descarga solo ocurre una vez.

## Actualizar a una nueva versión

1. Publique la versión desde su PC:
   ```bash
   git tag v0.2.0 && git push origin v0.2.0
   ```
2. Espere a que termine el workflow **images** en la pestaña *Actions* del repositorio. Tarda unos 10 a 15 minutos y corre las pruebas antes de publicar.
3. En Dockhand, edite el stack, cambie `ORQUESTARR_VERSION=0.4.0` y pulse **Save & redeploy**.

Si una versión nueva cambia el `docker-compose.yml` (lo indicará el changelog o el commit), pegue también el compose nuevo.

Las migraciones de la base de datos se aplican solas y los trabajos que estaban en curso se recuperan.

Si prefiere seguir siempre la última compilación de `main` en lugar de fijar versiones, use `ORQUESTARR_VERSION=main` y `ORQUESTARR_PULL_POLICY=always`, y redespliegue cuando quiera actualizar. Fijar versiones es más predecible.

## Nginx Proxy Manager

- **Opción A (recomendada):** no cambie nada. En NPM, cree un Proxy Host hacia `IP_DEL_NAS:8080`.
- **Opción B (NPM en Docker en el mismo NAS, por nombre de contenedor):**
  1. En el compose pegado, descomente la línea `# - npm` del servicio `orquestarr` y el bloque `npm:` al final del archivo.
  2. Añada la variable `NPM_NETWORK` con el nombre de la red de NPM, que aparece en **Networks** de Dockhand.
  3. En NPM, apunte el Proxy Host a `orquestarr:8080`.

Detalles de SSL y cookies en [nginx-proxy-manager.md](nginx-proxy-manager.md).

## Problemas frecuentes

| Síntoma | Causa | Solución |
|---|---|---|
| `denied`, `unauthorized` o `manifest unknown` al desplegar | Falta el registro ghcr.io en Dockhand, el token no tiene `read:packages` o esa versión aún no se publicó | Paso 1; revise la pestaña *Actions* del repositorio |
| `Defina MUSIC_PATH` o `Defina APP_DATA_PATH` | Falta la variable en el `.env` del stack | Complete las variables |
| `orquestarr` se reinicia en bucle con `Permission denied` en `/data` | `APP_DATA_PATH` no es escribible por `PUID:PGID` | `sudo chown -R PUID:PGID APP_DATA_PATH` |
| `bind source path does not exist` | No existe la carpeta indicada | Créela (paso 2) |
| Pistas en error con "no se pudo escribir el .lrc" | `PUID` no puede crear archivos en la carpeta de la música | Dé permiso de escritura en las carpetas, no hace falta en los audios |
| El worker no toma trabajos | Hay menos memoria libre que `min_free_memory_mb` | Revise el Panel; ajuste el umbral en Ajustes |
