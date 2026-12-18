"""Traducción de los mensajes del servidor (español e inglés)."""
import json
import os
import re
from pathlib import Path

import pytest

from app import i18n
from app.i18n import T, plain, render, render_tree

from .conftest import setup_admin

APP = Path(i18n.__file__).parent.parent
# Prefijos de claves que se construyen en tiempo de ejecución, con todos sus valores posibles.
DYNAMIC = {
    "action.": ["lookup", "align", "transcribe", "cancel", "skip", "unskip"],
    "review_action.": ["approve", "discard", "lookup", "align", "transcribe", "skip"],
    "jobtype.": ["lookup", "align", "transcribe"],
    "trigger.": ["manual", "startup", "scheduled"],
    "tag.": ["title", "artist", "album", "duration"],
    "hist.lrclib_": [f"{s}{b}" for s in ("published", "skipped", "error") for b in ("", "_bare")],
}


def _keys_used(root: Path) -> set[str]:
    used: set[str] = set()
    for f in root.rglob("*.py"):
        used |= set(re.findall(r'\bT\(\s*"([a-z_.]+)"', f.read_text(encoding="utf-8")))
    return used


def test_catalogs_have_same_keys_and_placeholders():
    es, en = i18n.catalog("es"), i18n.catalog("en")
    assert set(es) == set(en)
    for k in es:
        ph = lambda s: set(re.findall(r"\{(\w+)", s))  # noqa: E731
        assert ph(es[k]) == ph(en[k]), k


@pytest.mark.parametrize("root", [APP, Path(os.environ.get("ORQ_WORKER_SRC", APP.parents[1] / "worker"))])
def test_every_key_used_exists(root):
    if not root.is_dir():
        pytest.skip(f"sin código en {root}")
    es = i18n.catalog("es")
    missing = []
    for key in _keys_used(root):
        if key in DYNAMIC:
            missing += [key + v for v in DYNAMIC[key] if key + v not in es]
        elif key.endswith((".", "_")) and key != "src.":
            missing.append(key + "*")
        elif not key.endswith(".") and key not in es:
            missing.append(key)
    assert not missing


def test_render_params_nested_lists_and_decimals():
    msg = T("hist.job_error", type=T("jobtype.align"), error=T("list", items=[T("lrc.no_text"), "x"]))
    assert render(msg, "es") == "Error definitivo en sincronización: no contiene texto; x"
    assert render(msg, "en") == "Final error in sync: contains no text; x"
    q = T("reason.low_quality", score=0.5, min=0.7)
    assert render(q, "es") == "calidad 0,50 < 0,70" and render(q, "en") == "quality 0.50 < 0.70"
    assert render("texto antiguo sin codificar", "en") == "texto antiguo sin codificar"
    assert render(T("src.desconocida"), "en") == "desconocida"
    assert render_tree({T("skip.busy"): [T("skip.invalid")]}, "en") == {"already has an active job": ["invalid"]}
    assert plain(T("lrc.no_text")) == "no contiene texto"


def test_pick_lang():
    assert i18n.pick_lang("en") == "en"
    assert i18n.pick_lang(None, accept="en-GB,en;q=0.9") == "en"
    assert i18n.pick_lang("fr", accept="fr-FR,es;q=0.8") == "es"
    assert i18n.pick_lang(None) == "es"


def test_api_errors_follow_request_language(api, env):
    setup_admin(api, env)
    api.cookies.clear()
    bad = {"username": "admin", "password": "no-es-la-clave-1"}
    assert api.post("/api/auth/login", json=bad).json()["detail"] == "usuario o contraseña incorrectos"
    r = api.post("/api/auth/login", json=bad, headers={"X-UI-Lang": "en"})
    assert r.json()["detail"] == "incorrect username or password"
    r = api.post("/api/auth/login", json=bad, headers={"Accept-Language": "en-US,en;q=0.9"})
    assert r.json()["detail"] == "incorrect username or password"
    assert "\x1e" not in r.text


def test_history_is_stored_as_key_and_shown_in_each_language(authed):
    assert authed.post("/api/queue/pause").status_code == 200
    es = authed.get("/api/history").json()["items"][0]["message"]
    en = authed.get("/api/history", headers={"X-UI-Lang": "en"}).json()["items"][0]["message"]
    assert es.startswith("Cola de IA en pausa") and en.startswith("AI queue paused")


def test_settings_validation_errors_translated(authed):
    r = authed.put("/api/settings", json={"values": {"scan_interval_hours": 0}}, headers={"X-UI-Lang": "en"})
    assert r.status_code == 422
    body = r.json()["detail"]
    assert body["message"] == "invalid values" and body["errors"]["scan_interval_hours"].startswith("must be between")


def test_ui_language_setting_in_status(authed):
    assert authed.get("/api/auth/status").json()["ui_language"] == "auto"
    assert authed.put("/api/settings", json={"values": {"ui_language": "en"}}).status_code == 200
    assert authed.get("/api/auth/status").json()["ui_language"] == "en"
    assert authed.put("/api/settings", json={"values": {"ui_language": "fr"}}).status_code == 422


def test_json_catalog_files_are_valid_utf8():
    for lang in i18n.LANGS:
        json.loads((APP / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
