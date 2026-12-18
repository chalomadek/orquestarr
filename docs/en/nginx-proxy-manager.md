# Remote access with Nginx Proxy Manager (NPM)

*Español: [../nginx-proxy-manager.md](../nginx-proxy-manager.md)*

Orquestarr does not manage certificates and does not expose itself to the Internet. Remote access goes through your Nginx Proxy Manager with HTTPS.

Only the web port of the `orquestarr` container (8080) is published. The worker, the internal API (8090) and SQLite are never published.

## Option A: NPM points to the NAS IP (the simplest)

It works whether NPM runs on the same NAS or on another machine, and needs no shared Docker networks.

1. In NPM: **Hosts → Proxy Hosts → Add Proxy Host**.
2. *Details* tab:
   - Domain Names: `lyrics.yourdomain.com`
   - Scheme: `http`
   - Forward Hostname / IP: `NAS_LAN_IP`, for example `192.168.1.50`
   - Forward Port: `8080` (or your `ORQUESTARR_PORT`)
   - Block Common Exploits: on
   - Websockets Support: not needed
3. *SSL* tab: Let's Encrypt certificate, with **Force SSL** and **HTTP/2** on. HSTS is a good idea once everything works.
4. Optional, in the *Advanced* tab, for uninterrupted streaming of large audio files:
   ```nginx
   proxy_read_timeout 300s;
   proxy_buffering off;
   ```

If NPM is on the same NAS, you can restrict direct access by setting `ORQUESTARR_BIND=127.0.0.1` in `.env`. The port then only listens locally; in that case NPM must use `host.docker.internal` or option B.

## Option B: Docker network shared with NPM

Only works if NPM runs in Docker **on the same host**.

1. Find the name of NPM's network:
   ```bash
   docker network ls
   ```
   It is usually `npm_default` or `nginx-proxy-manager_default`.
2. Set `NPM_NETWORK=npm_default` in `.env` (or in your stack manager's variables panel).
3. In `docker-compose.yml` (the one pasted into the stack manager or the one on the server), uncomment:
   - the `# - npm` line under the `orquestarr` service's `networks:`;
   - the `npm:` block at the end of the file.

   Then redeploy. Only the `orquestarr` container joins that network; the worker does not.
4. In NPM, use `orquestarr` as the *Forward Hostname*, with port `8080`.
5. If you no longer want direct LAN access, set `ORQUESTARR_BIND=127.0.0.1`.

## Cookies and headers

- With `COOKIE_SECURE=auto` (the default), the session cookie is marked `Secure` when the request arrives over HTTPS, detected through `X-Forwarded-Proto`, which NPM always sends. Access over `http://IP:8080` on the LAN keeps working.
- If you will only use HTTPS, set `COOKIE_SECURE=true`.
- The app already sends security headers (CSP, `X-Frame-Options`, `Referrer-Policy`, `X-Content-Type-Options`), so you do not need to add them in NPM.

## Recommendations

- Use a long password. Login has a progressive lockout against brute force, applied per real IP (the one NPM passes on) and per user.
- Optional: add an NPM *Access List* (by IP or with basic auth) as a second layer.
- Do not forward port 8080 directly on your router; always use the proxy with HTTPS.
- The import notice (`/api/hooks/import`) does not use a session but its own key. If Lidarr is on the same LAN, point it at `http://NAS_IP:8080`; there is no need to expose it through the proxy.
