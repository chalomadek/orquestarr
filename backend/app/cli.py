"""Utilidades de administración por línea de comandos (dentro del contenedor).

  python -m app.cli reset-password <usuario>    # pide la nueva contraseña por stdin
  python -m app.cli setup-token                 # muestra/regenera el token inicial (sin usuarios)
  python -m app.cli backup                      # respaldo inmediato de SQLite
  python -m app.cli restore <archivo.db>        # restaura un respaldo (detenga antes el servicio)
  python -m app.cli migrate                     # aplica migraciones pendientes
  python -m app.cli unlock                      # elimina bloqueos por intentos fallidos
"""
from __future__ import annotations

import getpass
import shutil
import sqlite3
import sys
from pathlib import Path

from . import security
from .config import get_config
from .db import backup_database, get_conn, init_db, now_iso, transaction


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd, args = argv[0], argv[1:]
    cfg = get_config()
    if cmd == "migrate":
        init_db()
        print("Migraciones aplicadas.")
        return 0
    if cmd == "backup":
        init_db()
        print(backup_database(keep=365))
        return 0
    if cmd == "restore":
        if not args:
            print("Indique el archivo de respaldo")
            return 1
        src = Path(args[0])
        if not src.is_absolute():
            src = cfg.backups_dir / src
        with sqlite3.connect(str(src)) as test:
            if test.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                print("El respaldo no supera integrity_check")
                return 2
        db = cfg.database_path
        if db.exists():
            safety = db.with_name(f"orquestarr-before-restore-{now_iso().replace(':', '')}.db")
            shutil.copy2(db, safety)
            print(f"Base actual copiada a {safety}")
        for suffix in ("-wal", "-shm"):
            p = db.with_name(db.name + suffix)
            if p.exists():
                p.unlink()
        shutil.copy2(src, db)
        init_db()
        print(f"Restaurado {src} -> {db}")
        return 0
    init_db()
    with get_conn() as conn:
        if cmd == "reset-password":
            if not args:
                print("Indique el usuario")
                return 1
            user = conn.execute("SELECT * FROM users WHERE username=?", (args[0],)).fetchone()
            if user is None:
                print("Usuario no encontrado")
                return 1
            pw = getpass.getpass("Nueva contraseña: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
            errors = security.validate_new_password(pw, user["username"])
            if errors:
                print("; ".join(errors))
                return 1
            with transaction(conn):
                conn.execute("UPDATE users SET password_hash=?, password_changed_at=? WHERE id=?",
                             (security.hash_password(pw), now_iso(), user["id"]))
                conn.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
                conn.execute("DELETE FROM auth_failures")
            print("Contraseña actualizada y sesiones cerradas.")
            return 0
        if cmd == "setup-token":
            token = security.ensure_setup_token(conn)
            print(token or "Ya existe un administrador; no se requiere token.")
            return 0
        if cmd == "unlock":
            conn.execute("DELETE FROM auth_failures")
            print("Bloqueos eliminados.")
            return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
