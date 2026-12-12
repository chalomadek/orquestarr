# Despliegue con Dockhand (stack Git)

Dockhand clona este repositorio privado en el NAS y ejecuta `docker compose` con las variables que usted defina en su panel. Las imágenes las compila GitHub Actions y se publican en GitHub Container Registry (GHCR), así el N100 no tiene que compilar nada.

```
git push / tag vX.Y.Z ──► GitHub Actions ──► pruebas ──► ghcr.io/chalomadek/orquestarr[-worker]:X.Y.Z
                                                                   │
NAS: Dockhand (stack Git) ── git pull ── docker compose up ◄──────┘ (pull con token)
```

## 1. Token de GitHub para el NAS

Dockhand necesita dos accesos: clonar el repositorio privado y descargar las imágenes privadas de GHCR. Un único *Personal Access Token (classic)* cubre ambos.

1. GitHub → **Settings → Developer settings → Personal access tokens → Tokens (classic) → Generate new token**.
2. Permisos: `repo` (leer el repositorio privado) y `read:packages` (descargar imágenes).
3. Caducidad: la que prefiera. Cuando caduque, actualícelo en Dockhand.

Si prefiere separar los permisos, use un token *fine-grained* con **Contents: Read-only** sobre `orquestarr` para Git y un token classic con solo `read:packages` para el registro. GHCR no acepta tokens fine-grained.

## 2. Registrar credenciales en Dockhand

- **Settings → Git → Credentials**: añada una credencial con usuario `chalomadek` y el token como contraseña. Si ya tiene una clave SSH desplegada en GitHub, también puede usarla.
- **Settings → Git → Repositories**: añada `https://github.com/chalomadek/orquestarr.git` (o `git@github.com:chalomadek/orquestarr.git` con SSH), con la credencial anterior.
- **Settings → Registries**: añada `ghcr.io` con usuario `chalomadek` y el token como contraseña.

## 3. Preparar carpetas en el NAS

Solo tiene que existir la carpeta de la música. La carpeta de datos (`APP_DATA_PATH`) la crea y la prepara el servicio `orquestarr-init`: crea las subcarpetas y asigna el propietario `PUID:PGID`. Ya no hace falta ejecutar `scripts/init.sh`.

Averigüe `PUID` y `PGID` con `id <usuario>` por SSH, o en el panel de usuarios de UGOS. Ese usuario necesita:
- leer la música;
- **crear archivos** en sus carpetas, para escribir los `.lrc`. Los audios no se modifican nunca.

## 4. Crear el stack

**Stacks → Create → Git**:

| Campo | Valor |
|---|---|
| Nombre | `orquestarr` |
| Repositorio | `chalomadek/orquestarr` |
| Rama | `main` |
| Compose file path | `docker-compose.yml` (o `docker-compose.npm.yml`, ver abajo) |
| Context directory | vacío (raíz del repositorio) |
| Build images on deploy | **No** (las imágenes vienen de GHCR) |
| Re-pull images | No, salvo que use `ORQUESTARR_VERSION=main` |
| Auto-sync | Opcional (por ejemplo, una vez al día) |

En el panel de **variables de entorno** del stack, pegue el contenido de [.env.example](../.env.example) y ajuste al menos estas:

```env
MUSIC_PATH=/volume1/Musica
APP_DATA_PATH=/volume1/docker/orquestarr
PUID=1000
PGID=10
ORQUESTARR_VERSION=0.1.0
```

Las rutas son ejemplos: use las reales de su NAS. El archivo `.env` no está en el repositorio. Dockhand guarda estas variables por stack y las aplica en cada despliegue.

Pulse **Deploy**. En el registro verá esta secuencia:
1. `orquestarr-init` → "/data listo" (termina con código 0, es normal que quede *Exited*).
2. `orquestarr` → *healthy*.
3. `orquestarr-worker` → *healthy*.

## 5. Primer acceso

Abra en Dockhand los logs del contenedor `orquestarr` y busque `Token de un solo uso`. También está en `APP_DATA_PATH/config/setup.token`.

Luego abra `http://IP_DEL_NAS:8080` y cree el administrador con ese token.

## Actualizar a una nueva versión

1. En su PC, publique la versión:
   ```bash
   git tag v0.2.0
   git push origin v0.2.0
   ```
   GitHub Actions compila, prueba y publica las imágenes `:0.2.0`. Tarda unos 10 a 15 minutos; se puede ver en la pestaña **Actions**.
2. En Dockhand, cambie la variable `ORQUESTARR_VERSION=0.2.0` y pulse **Deploy**.

Las migraciones de base de datos se aplican solas y los trabajos en curso se recuperan.

Para seguir siempre la rama principal, en lugar de fijar versiones, use `ORQUESTARR_VERSION=main` y active **Re-pull images**. Fijar versiones es más predecible.

## Compilar en el NAS (sin GHCR)

Si no quiere usar GHCR, active **Build images on deploy** en el stack o ponga `ORQUESTARR_PULL_POLICY=build`. Dockhand compilará las imágenes a partir del repositorio clonado.

En un N100, la primera compilación tarda bastante (descarga ~1 GB de PyTorch y compila el frontend) y necesita ~6 GB libres para las capas. Además, si con `missing` no se puede descargar la imagen, por ejemplo porque falta la credencial del registro, Compose la compila automáticamente. Si un despliegue tarda mucho, revise primero el paso 2.

## Nginx Proxy Manager

- **Opción A (recomendada):** use `docker-compose.yml` y apunte el Proxy Host de NPM a `IP_DEL_NAS:8080`.
- **Opción B (misma red Docker):** como *Compose file path* ponga `docker-compose.npm.yml` y añada la variable `NPM_NETWORK=<red de NPM>`; el nombre de la red se ve en **Networks** de Dockhand. En NPM apunte a `orquestarr:8080`. Requiere Docker Compose 2.24 o superior.

Detalles de SSL y cabeceras en [nginx-proxy-manager.md](nginx-proxy-manager.md).

## Problemas frecuentes

| Síntoma | Causa | Solución |
|---|---|---|
| `denied` / `unauthorized` al descargar de ghcr.io y luego compila | Falta la credencial del registro o el token no tiene `read:packages` | Paso 2 |
| `manifest unknown` | La versión indicada aún no se publicó | Revise la pestaña Actions o use una etiqueta existente |
| `Defina MUSIC_PATH` | Falta la variable en el stack | Panel de variables |
| `orquestarr-init` termina con error | `APP_DATA_PATH` está en un volumen de solo lectura | Use una carpeta escribible |
| Error al escribir `.lrc` | El usuario `PUID` no puede crear archivos en la carpeta de la música | Dar permiso de escritura en las carpetas |
