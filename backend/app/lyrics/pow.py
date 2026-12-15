"""Prueba de trabajo de LRCLIB para obtener un token de publicación.

Algoritmo (igual que el solver de referencia de LRCGET): buscar el menor entero
``nonce`` tal que SHA-256(prefix + str(nonce)), comparado byte a byte, sea menor o
igual que ``target`` (hexadecimal). El token es ``"{prefix}:{nonce}"``.

Se ejecuta en un proceso aparte (``python -m app.lyrics.pow PREFIX TARGET``) para no
bloquear el servidor web: imprime el nonce o termina con código 1.
"""
from __future__ import annotations

import hashlib
import sys
import time


def solve(prefix: str, target_hex: str, *, deadline: float | None = None) -> str | None:
    target = bytes.fromhex(target_hex)
    if len(target) != 32:
        raise ValueError("target debe tener 32 bytes")
    base = hashlib.sha256(prefix.encode())
    nonce = 0
    while True:
        # Comprobar el plazo cada ~65 000 intentos para no pagar time() en cada vuelta.
        if deadline is not None and nonce & 0xFFFF == 0 and time.monotonic() > deadline:
            return None
        h = base.copy()
        h.update(str(nonce).encode())
        if h.digest() <= target:
            return str(nonce)
        nonce += 1


def valid(prefix: str, target_hex: str, nonce: str) -> bool:
    return hashlib.sha256((prefix + nonce).encode()).digest() <= bytes.fromhex(target_hex)


if __name__ == "__main__":  # pragma: no cover - se prueba a través de lrclib_publish
    if len(sys.argv) != 4:
        sys.exit(2)
    res = solve(sys.argv[1], sys.argv[2], deadline=time.monotonic() + float(sys.argv[3]))
    if res is None:
        sys.exit(1)
    print(res)
