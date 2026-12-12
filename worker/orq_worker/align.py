"""Alineamiento forzado con modelos wav2vec2 de WhisperX.

Dos modos:
1. Transcripción: segmentos de Faster-Whisper (<= ~30 s) -> whisperx.align()
   (tiempos por palabra con puntuación).
2. Letra conocida sin timestamps: whisperx.align() exige ventanas ya segmentadas
   y calcula la emisión de cada segmento de una vez; para una canción completa
   (3-8 min) la autoatención de wav2vec2 necesitaría varios GB. Por eso se usa el
   cargador de modelos de WhisperX (load_align_model) y aquí se calcula la emisión
   por bloques de 20 s y una alineación CTC (Viterbi) global sobre toda la letra,
   con memoria acotada (~T x 2N bytes de punteros).

La alineación de voz hablada no es perfecta con canto: se calcula una confianza
heurística y los resultados dudosos se marcan para revisión.
"""
from __future__ import annotations

import gc
import logging
import re
import unicodedata
from typing import Callable

import numpy as np

log = logging.getLogger("orq_worker.align")

SR = 16000
HOP = 320  # muestras por frame de wav2vec2 a 16 kHz


class NoAlignModel(Exception):
    pass


def load_align_model(language: str, model_dir: str):
    import whisperx
    try:
        return whisperx.load_align_model(language_code=language, device="cpu", model_dir=model_dir)
    except ValueError as exc:
        raise NoAlignModel(str(exc)) from exc


def align_model_name(language: str) -> str | None:
    try:
        from whisperx.alignment import DEFAULT_ALIGN_MODELS_HF, DEFAULT_ALIGN_MODELS_TORCH
    except ImportError:
        return None
    return DEFAULT_ALIGN_MODELS_TORCH.get(language) or DEFAULT_ALIGN_MODELS_HF.get(language)


# --------------------------------------------------------------------------- texto

STOPWORDS = {
    "es": {"el", "la", "de", "que", "y", "en", "un", "una", "no", "me", "te", "mi", "tu", "es", "por", "con", "para",
           "lo", "se", "los", "las", "yo", "como", "pero", "más", "corazón", "amor", "quiero", "estoy", "porque"},
    "en": {"the", "and", "you", "i", "to", "a", "of", "in", "is", "it", "my", "me", "your", "that", "on", "for",
           "be", "we", "all", "love", "don't", "can't", "i'm", "with", "know", "baby", "oh", "what", "just"},
    "pt": {"o", "a", "de", "que", "e", "não", "eu", "você", "meu", "minha", "com", "um", "uma", "pra", "para",
           "do", "da", "em", "no", "na", "te", "se", "mais", "coração", "amor", "quero", "estou", "sou"},
    "fr": {"le", "la", "les", "de", "et", "je", "tu", "il", "est", "pas", "que", "qui", "un", "une", "dans", "mon",
           "ma", "moi", "toi", "pour", "avec", "sur", "c'est", "j'ai", "amour", "ne", "vous", "nous"},
    "de": {"der", "die", "das", "und", "ich", "du", "nicht", "ist", "ein", "eine", "mich", "dich", "mein", "dein",
           "mit", "auf", "für", "es", "wir", "sie", "zu", "liebe", "bin", "auch", "noch", "so"},
    "it": {"il", "la", "di", "che", "e", "non", "io", "tu", "un", "una", "mi", "ti", "per", "con", "sono", "è",
           "del", "della", "amore", "cuore", "ma", "se", "come", "più", "nel", "voglio"},
}


def detect_language_text(text: str) -> tuple[str | None, float]:
    words = re.findall(r"[\w']+", text.lower())
    if len(words) < 8:
        return None, 0.0
    scores = {lang: sum(1 for w in words if w in sw) for lang, sw in STOPWORDS.items()}
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    (best, s1), (_, s2) = ranked[0], ranked[1]
    if s1 < 3:
        return None, 0.0
    margin = (s1 - s2) / s1
    if margin < 0.25:
        return None, margin
    return best, margin


SECTION_RE = re.compile(r"^[\[(](?:verse|verso|chorus|coro|estribillo|bridge|puente|intro|outro|pre-?chorus|"
                        r"pre-?coro|hook|refr[aá]n)[^\])]*[\])]$", re.I)
TS_RE = re.compile(r"\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]")


def lyric_lines(text: str) -> list[str]:
    out = []
    for raw in (text or "").replace("\r", "\n").split("\n"):
        s = TS_RE.sub("", raw).strip()
        if not s or SECTION_RE.match(s):
            continue
        if re.match(r"^\[[a-z]{2,6}:.*\]$", s, re.I):  # metadatos LRC
            continue
        out.append(s)
    return out


def _tokenize_line(line: str, dictionary: dict[str, int], delimiter: str | None) -> list[int | None]:
    """Convierte una línea a ids del diccionario. None = comodín (carácter desconocido)."""
    toks: list[int | None] = []
    for ch in line.lower():
        if ch.isspace():
            if delimiter and toks and toks[-1] != dictionary[delimiter]:
                toks.append(dictionary[delimiter])
            continue
        if ch in dictionary:
            toks.append(dictionary[ch])
            continue
        base = unicodedata.normalize("NFKD", ch)
        base = "".join(c for c in base if not unicodedata.combining(c))
        if base and all(c in dictionary for c in base):
            toks.extend(dictionary[c] for c in base)
        elif ch.isalnum():
            toks.append(None)
        # puntuación: se ignora
    while toks and delimiter and toks[-1] == dictionary[delimiter]:
        toks.pop()
    return toks


# --------------------------------------------------------------------------- emisiones

def compute_emissions(model, meta: dict, audio16: np.ndarray, progress: Callable[[float], None],
                      should_cancel: Callable[[], bool], cancelled_exc: type[Exception],
                      chunk_s: float = 20.0, ctx_s: float = 1.0):
    import torch
    total = len(audio16)
    chunk = int(chunk_s * SR)
    ctx = int(ctx_s * SR)
    outs = []
    with torch.inference_mode():
        for start in range(0, total, chunk):
            if should_cancel():
                raise cancelled_exc()
            a = max(0, start - ctx)
            b = min(total, start + chunk + ctx)
            wav = torch.from_numpy(audio16[a:b]).unsqueeze(0)
            if wav.shape[-1] < 400:
                wav = torch.nn.functional.pad(wav, (0, 400 - wav.shape[-1]))
            if meta["type"] == "torchaudio":
                em, _ = model(wav)
            else:
                em = model(wav).logits
            em = torch.log_softmax(em, dim=-1)[0]
            frames_per_sample = em.shape[0] / wav.shape[-1]
            lead = int(round((start - a) * frames_per_sample))
            keep = int(round((min(total, start + chunk) - start) * frames_per_sample))
            outs.append(em[lead:lead + keep].clone())
            del em, wav
            progress(min(1.0, (start + chunk) / total))
    emission = torch.cat(outs, dim=0)
    return emission, total / max(1, emission.shape[0])  # muestras por frame


def _blank_id(dictionary: dict[str, int]) -> int:
    for k in ("[pad]", "<pad>"):
        if k in dictionary:
            return dictionary[k]
    return 0


def ctc_viterbi(emission, tokens: list[int], blank: int):
    """Viterbi CTC con estados intercalados blank/token. Devuelve, por token, (frame_ini, frame_fin, score)."""
    import torch
    T, _ = emission.shape
    N = len(tokens)
    S = 2 * N + 1
    if T < N:
        raise ValueError("audio demasiado corto para la letra")
    state_tok = torch.full((S,), blank, dtype=torch.long)
    state_tok[1::2] = torch.tensor(tokens, dtype=torch.long)
    allow_skip = torch.zeros(S, dtype=torch.bool)
    tok_t = torch.tensor(tokens, dtype=torch.long)
    if N > 1:
        allow_skip[3::2] = tok_t[1:] != tok_t[:-1]
    neg = torch.tensor(float("-inf"))
    score = torch.full((S,), float("-inf"))
    score[0] = emission[0, blank]
    score[1] = emission[0, tokens[0]]
    back = torch.zeros((T, S), dtype=torch.int8)
    for t in range(1, T):
        s1 = torch.cat([neg.view(1), score[:-1]])
        s2 = torch.cat([neg.view(1).expand(2), score[:-2]])
        s2 = torch.where(allow_skip, s2, neg)
        stacked = torch.stack([score, s1, s2])
        best, arg = stacked.max(dim=0)
        back[t] = arg.to(torch.int8)
        score = best + emission[t, state_tok]
    end = S - 1 if score[S - 1] >= score[S - 2] else S - 2
    if not torch.isfinite(score[end]):
        raise ValueError("no se encontró un camino de alineación")
    # Retroceso
    s = end
    back_np = back.numpy()
    ps_np = np.empty(T, dtype=np.int64)
    for t in range(T - 1, -1, -1):
        ps_np[t] = s
        s -= int(back_np[t, s])
    path_states = torch.from_numpy(ps_np)
    probs = emission[torch.arange(T), state_tok[path_states]].exp()
    spans: list[tuple[int, int, float]] = []
    ps = path_states.numpy()
    pr = probs.numpy()
    for n in range(N):
        st = 2 * n + 1
        idx = np.nonzero(ps == st)[0]
        if len(idx) == 0:
            spans.append((-1, -1, 0.0))
        else:
            spans.append((int(idx[0]), int(idx[-1]), float(pr[idx].mean())))
    return spans


def align_known_lyrics(lines: list[str], model, meta: dict, audio16: np.ndarray,
                       progress: Callable[[float, str], None], should_cancel: Callable[[], bool],
                       cancelled_exc: type[Exception]) -> dict:
    import torch
    dictionary = meta["dictionary"]
    blank = _blank_id(dictionary)
    delimiter = "|" if "|" in dictionary else (" " if " " in dictionary else None)
    progress(0.0, "calculando emisiones")
    emission, spf = compute_emissions(model, meta, audio16, lambda p: progress(0.7 * p, f"alineando {int(70 * p)}%"),
                                      should_cancel, cancelled_exc)
    # comodín para caracteres fuera del vocabulario
    non_blank = torch.ones(emission.shape[1], dtype=torch.bool)
    non_blank[blank] = False
    wildcard = emission[:, non_blank].max(dim=1).values
    emission = torch.cat([emission, wildcard.unsqueeze(1)], dim=1)
    wild_id = emission.shape[1] - 1

    tokens: list[int] = []
    owner: list[int] = []  # índice de línea por token (-1 para separadores)
    for li, line in enumerate(lines):
        toks = [wild_id if t is None else t for t in _tokenize_line(line, dictionary, delimiter)]
        if not toks:
            continue
        if tokens and delimiter:
            tokens.append(dictionary[delimiter])
            owner.append(-1)
        tokens.extend(toks)
        owner.extend([li] * len(toks))
    if not tokens:
        raise NoAlignModel("ningún carácter de la letra existe en el vocabulario del modelo")
    est_bytes = emission.shape[0] * (2 * len(tokens) + 1)
    if est_bytes > 1_500_000_000:
        raise MemoryError(f"alineación global demasiado grande ({est_bytes // 2**20} MB)")
    if should_cancel():
        raise cancelled_exc()
    progress(0.75, "Viterbi CTC")
    spans = ctc_viterbi(emission, tokens, blank)
    del emission
    gc.collect()
    sec_per_frame = spf / SR
    out_lines = []
    for li, line in enumerate(lines):
        idx = [k for k, o in enumerate(owner) if o == li]
        if not idx:
            continue
        sp = [spans[k] for k in idx if spans[k][0] >= 0]
        if not sp:
            continue
        start = sp[0][0] * sec_per_frame
        end = (sp[-1][1] + 1) * sec_per_frame
        score = float(np.mean([s[2] for s in sp]))
        out_lines.append({"time": round(start, 2), "end": round(end, 2), "text": line, "score": round(score, 3)})
    progress(1.0, "alineación completada")
    return {"lines": out_lines, **quality(out_lines, len(audio16) / SR)}


def quality(lines: list[dict], duration: float) -> dict:
    """Confianza heurística y motivos de revisión para una alineación."""
    warnings: list[str] = []
    if not lines:
        return {"confidence": 0.0, "warnings": ["sin líneas alineadas"], "review_reason": "sin líneas alineadas"}
    scores = np.array([ln.get("score") or 0.0 for ln in lines])
    mean = float(scores.mean())
    low = float((scores < 0.08).mean())
    compressed = 0
    for ln in lines:
        dur = (ln.get("end") or ln["time"]) - ln["time"]
        if dur < 0.035 * max(4, len(ln["text"])):
            compressed += 1
    compressed_ratio = compressed / len(lines)
    span = lines[-1]["time"] - lines[0]["time"]
    # Mapeo empírico: prob. CTC media ~0.15 -> dudosa, >=0.45 -> buena (calibrar con datos reales).
    conf = max(0.0, min(1.0, (mean - 0.10) / 0.35))
    conf *= 1.0 - 0.6 * low
    conf *= 1.0 - 0.7 * max(0.0, compressed_ratio - 0.1)
    reason = None
    if compressed_ratio > 0.25:
        reason = f"{int(compressed_ratio * 100)}% de líneas comprimidas (alineación probablemente fallida)"
    elif low > 0.3:
        reason = f"{int(low * 100)}% de líneas con puntuación muy baja"
    elif duration > 60 and len(lines) >= 6 and span < duration * 0.2:
        reason = "las líneas se concentran en una parte muy pequeña de la canción"
    if reason:
        warnings.append(reason)
    return {"confidence": round(conf, 3), "warnings": warnings, "review_reason": reason,
            "stats": {"mean_score": round(mean, 3), "low_ratio": round(low, 3),
                      "compressed_ratio": round(compressed_ratio, 3)}}


def align_transcript(segments: list[dict], model, meta: dict, audio16: np.ndarray) -> list[dict]:
    """whisperx.align sobre segmentos de Faster-Whisper; devuelve segmentos con palabras."""
    import whisperx
    transcript = [{"start": s["start"], "end": s["end"], "text": s["text"]} for s in segments]
    result = whisperx.align(transcript, model, meta, audio16, "cpu", return_char_alignments=False,
                            print_progress=False)
    return result.get("segments", [])


def words_to_lines(aligned_segments: list[dict], max_words: int = 10, gap: float = 0.8) -> list[dict]:
    lines: list[dict] = []
    for seg in aligned_segments:
        words = [w for w in seg.get("words", []) if isinstance(w.get("start"), (int, float))
                 and w["start"] == w["start"]]
        if not words:
            text = (seg.get("text") or "").strip()
            if text and isinstance(seg.get("start"), (int, float)):
                lines.append({"time": round(float(seg["start"]), 2), "end": float(seg.get("end") or seg["start"]),
                              "text": text, "score": None, "words": []})
            continue
        cur: list[dict] = []
        for w in words:
            if cur:
                prev_end = cur[-1].get("end") or cur[-1]["start"]
                if w["start"] - prev_end > gap or (len(cur) >= max_words and w["start"] - prev_end > 0.2) \
                        or len(cur) >= max_words * 1.6:
                    lines.append(_mk_line(cur))
                    cur = []
            cur.append(w)
        if cur:
            lines.append(_mk_line(cur))
    lines.sort(key=lambda x: x["time"])
    return lines


def _mk_line(words: list[dict]) -> dict:
    scores = [w["score"] for w in words if isinstance(w.get("score"), (int, float))]
    return {
        "time": round(float(words[0]["start"]), 2),
        "end": round(float(words[-1].get("end") or words[-1]["start"]), 2),
        "text": " ".join(str(w.get("word", "")).strip() for w in words).strip(),
        "score": round(float(np.mean(scores)), 3) if scores else None,
        "words": [{"start": round(float(w["start"]), 2),
                   "end": round(float(w["end"]), 2) if isinstance(w.get("end"), (int, float)) else None,
                   "text": str(w.get("word", "")).strip(),
                   "score": w.get("score")} for w in words],
    }
