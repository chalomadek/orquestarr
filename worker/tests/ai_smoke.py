"""Prueba de humo con modelos reales (no forma parte de pytest por defecto).

Uso dentro del contenedor del worker:
  python /app/tests/ai_smoke.py /music/archivo.wav transcribe [idioma]
  python /app/tests/ai_smoke.py /music/archivo.wav align "letra línea 1|línea 2|..." [idioma]

Imprime el resultado, tiempos por etapa y memoria máxima (VmHWM) del proceso.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, "/app")

from orq_worker import main as wm  # noqa: E402
from orq_worker.processor import Reporter, run_job  # noqa: E402


class Q:
    def put(self, item):
        kind, payload = item
        if kind == "progress":
            print(f"  [{payload['status']:>12}] {payload['progress'] * 100:5.1f}%  {payload['detail']}", flush=True)


def main() -> None:
    audio, jtype = sys.argv[1], sys.argv[2]
    lyrics = sys.argv[3] if jtype == "align" else None
    lang = sys.argv[4] if jtype == "align" and len(sys.argv) > 4 else (sys.argv[3] if jtype == "transcribe" and len(sys.argv) > 3 else "")
    os.environ.update(wm.model_env())
    for var in ("HF_HOME", "TORCH_HOME", "NLTK_DATA", "XDG_CACHE_HOME"):
        os.makedirs(os.environ[var], exist_ok=True)
    root = Path(os.environ.get("ORQ_MUSIC_ROOT", "/music"))
    job = {"id": 0, "type": jtype, "track": {"path": str(Path(audio).relative_to(root)), "duration": None},
           "settings": {"cpu_threads": int(os.environ.get("THREADS", "3")), "whisper_model": os.environ.get("WMODEL", "small"),
                        "whisper_compute_type": "int8", "whisper_beam_size": 3, "demucs_model": "htdemucs",
                        "demucs_for_align": True, "preferred_language": lang, "max_track_minutes": 15},
           "lyrics": lyrics.replace("|", "\n") if lyrics else None}
    peak = {"v": 0}
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            for line in Path("/proc/self/status").read_text().splitlines():
                if line.startswith("VmHWM:"):
                    peak["v"] = int(line.split()[1]) // 1024
            time.sleep(0.5)

    threading.Thread(target=watch, daemon=True).start()
    t0 = time.monotonic()
    ev = threading.Event()
    res = run_job(job, Reporter(Q(), jtype, ev))
    stop.set()
    lines = res.pop("lines", [])
    for ln in lines:
        ln.pop("words", None)
    print(json.dumps({"result": res, "lines": lines, "seconds": round(time.monotonic() - t0, 1),
                      "peak_rss_mb": peak["v"]}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
