# Acceso remoto con Nginx Proxy Manager (NPM)

*English: [en/nginx-proxy-manager.md](en/nginx-proxy-manager.md)*

Orquestarr no gestiona certificados ni se expone a Internet por sí mismo. El acceso remoto pasa por su Nginx Proxy Manager con HTTPS.

Solo se publica el puerto web del contenedor `orquestarr` (8080). El worker, la API interna (8090) y SQLite no se publican nunca.

## Opción A: NPM apunta a la IP del NAS (la más simple)

Funciona tanto si NPM corre en el mismo NAS como en otra máquina, y no requiere redes Docker compartidas.

1. En NPM: **Hosts → Proxy Hosts → Add Proxy Host**.
2. Pestaña *Details*:
   - Domain Names: `letras.sudominio.cl`
   - Scheme: `http`
   - Forward Hostname / IP: `IP_LAN_DEL_NAS`, por ejemplo `192.168.1.50`
   - Forward Port: `8080` (o su `ORQUESTARR_PORT`)
   - Block Common Exploits: activado
   - Websockets Support: no es necesario
3. Pestaña *SSL*: certificado Let's Encrypt, **Force SSL** y **HTTP/2** activados. HSTS es recomendable una vez que todo funcione.
4. Opcional, en la pestaña *Advanced*, para subir audio pesado o hacer streaming sin cortes:
   ```nginx
   proxy_read_timeout 300s;
   proxy_buffering off;
   ```

Si NPM está en el mismo NAS, puede limitar el acceso directo poniendo `ORQUESTARR_BIND=127.0.0.1` en `.env`. Así el puerto solo escucha localmente; en ese caso NPM debe usar `host.docker.internal` o la opción B.

## Opción B: red Docker compartida con NPM

Solo sirve si NPM corre en Docker **en el mismo host**.

1. Averigüe el nombre de la red de NPM:
   ```bash
   docker network ls
   ```
   Suele llamarse `npm_default` o `nginx-proxy-manager_default`.
2. Defina `NPM_NETWORK=npm_default` en `.env` (o en el panel de variables de su gestor de stacks).
3. En `docker-compose.yml` (el pegado en el gestor de stacks o el del servidor), descomente:
   - la línea `# - npm` bajo `networks:` del servicio `orquestarr`;
   - el bloque `npm:` al final del archivo.

   Después redespliegue. Solo el contenedor `orquestarr` se une a esa red; el worker no.
4. En NPM, como *Forward Hostname* use `orquestarr`, con el puerto `8080`.
5. Si ya no quiere acceso directo por la LAN, ponga `ORQUESTARR_BIND=127.0.0.1`.

## Cookies y cabeceras

- Con `COOKIE_SECURE=auto` (valor por defecto), la cookie de sesión se marca `Secure` cuando la petición llega por HTTPS, detectado mediante `X-Forwarded-Proto`, que NPM envía siempre. El acceso por `http://IP:8080` en la LAN sigue funcionando.
- Si solo accederá por HTTPS, use `COOKIE_SECURE=true`.
- La aplicación ya envía cabeceras de seguridad (CSP, `X-Frame-Options`, `Referrer-Policy`, `X-Content-Type-Options`), así que no hace falta añadirlas en NPM.

## Recomendaciones

- Mantenga una contraseña larga. El inicio de sesión tiene bloqueo progresivo frente a fuerza bruta, que se aplica por IP real (la que entrega NPM) y por usuario.
- Opcional: añada en NPM una *Access List* (por IP o con autenticación básica) como segunda capa.
- No reenvíe el puerto 8080 directamente en el router; use siempre el proxy con HTTPS.
- El aviso de importación (`/api/hooks/import`) no usa sesión sino su propia clave. Si Lidarr está en la misma LAN, apúntelo a `http://IP_DEL_NAS:8080` y no hace falta exponerlo por el proxy.
