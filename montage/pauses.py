"""Silences longs (> 2 s) : détection fiable et coupe invisible.

1. Détection ADAPTATIVE du silence : le niveau sonore est mesuré toutes les 20 ms, puis comparé au bruit de fond
   réel de TA pièce (et non à un seuil fixe) — fonctionne avec un fond vert remplacé, un ventilateur, un micro
   bruyant, dans toutes les langues (on ne regarde que le son, pas les mots).
2. Réparation des horodatages : la transcription « étire » parfois un mot sur une pause ; on le raccourcit pour que la
   pause soit vue (sinon elle resterait dans la vidéo).
3. Effet à la coupe, choisi selon ta position (comparaison des images de part et d'autre) :
   - tu n'as presque pas bougé → changement de plan (zoom avant/arrière) : la coupe devient un « changement de
     caméra », sans saut visible ;
   - tu as bougé → fondu enchaîné doux de 0,24 à 0,32 s (fait avec les images du silence supprimé : la durée et la
     synchro du son ne changent pas)."""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import numpy as np

from .config import FPS

log = logging.getLogger("montage.pauses")
SR = 8000
HOP = 160          # 20 ms


def quiet_intervals(src: Path, work: Path, min_len: float = 0.4) -> list[tuple[float, float]]:
    """Intervalles calmes (bruit de fond de ta pièce) d'au moins min_len secondes. Mis en cache."""
    cache = work / "quiet.json"
    try:
        return [tuple(x) for x in json.loads(cache.read_text(encoding="utf-8"))]
    except (OSError, ValueError):
        pass
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(src), "-vn", "-ac", "1",
                            "-ar", str(SR), "-f", "s16le", "-"], capture_output=True, timeout=1800)
        x = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("analyse du son impossible : %s", e)
        return []
    n = len(x) // HOP
    if n < 50:
        return []
    rms = np.sqrt(np.mean(x[:n * HOP].reshape(n, HOP) ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms + 1e-9)
    speech = float(np.percentile(db, 90))
    # BRUIT DE FOND RÉEL : une vidéo passée par le fond vert, TikTok ou un « noise gate » contient des passages de silence
    # NUMÉRIQUE (−100 dB). Les prendre pour le bruit de fond plaçait le seuil vers −76 dB : tes vraies pauses (souffle,
    # pièce, ≈ −60 dB) n'étaient plus vues comme des silences et n'étaient pas coupées (vu le 07/12 : bruit de fond
    # « −101 dB », 5 coupes seulement). Le bruit de fond est donc mesuré hors silence numérique, et jamais à plus de
    # 50 dB sous ta voix.
    vivant = db[db > -90]
    floor_brut = float(np.percentile(db, 10))
    floor = float(np.percentile(vivant, 10)) if vivant.size > 50 else floor_brut
    floor = max(floor, speech - 50)
    if floor_brut < floor - 15:
        log.info("Silences : silence numérique détecté (%.0f dB) — bruit de fond réel retenu : %.0f dB", floor_brut, floor)
    if speech - floor < 10:          # son trop uniforme : impossible de distinguer silence et parole sans risque
        log.info("Silences : contraste son trop faible (%.0f dB), détection adaptative désactivée", speech - floor)
        out = []
    else:
        thr = min(floor + 0.30 * (speech - floor), speech - 14)
        quiet = db < thr
        # bouche les micro-bruits (clic, souffle bref ≤ 80 ms) au milieu d'un silence
        k = 0
        while k < n:
            if not quiet[k]:
                j = k
                while j < n and not quiet[j]:
                    j += 1
                if k > 0 and j < n and (j - k) <= 4:
                    quiet[k:j] = True
                k = j
            else:
                k += 1
        out, k = [], 0
        while k < n:
            if quiet[k]:
                j = k
                while j < n and quiet[j]:
                    j += 1
                a, b = k * HOP / SR, j * HOP / SR
                if b - a >= min_len:
                    out.append((round(a, 3), round(b, 3)))
                k = j
            else:
                k += 1
        log.info("Silences : bruit de fond %.0f dB, voix %.0f dB → %d passage(s) calme(s)", floor, speech, len(out))
    try:
        cache.write_text(json.dumps(out), encoding="utf-8")
    except OSError:
        pass
    return out


def merge(*lists) -> list[tuple[float, float]]:
    iv = sorted((float(a), float(b)) for lst in lists for a, b in (lst or []) if b > a)
    out: list[list[float]] = []
    for a, b in iv:
        if out and a <= out[-1][1] + 0.02:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def repair_words(words: list, quiet: list, min_q: float = 0.9) -> int:
    """Un mot qui « contient » un long calme (horodatage étiré par la transcription) est raccourci."""
    fixed = 0
    for w in words:
        if w["t1"] - w["t0"] < 1.1:
            continue
        for a, b in quiet:
            a2, b2 = max(a, w["t0"]), min(b, w["t1"])
            if b2 - a2 < min_q:
                continue
            if a2 > w["t0"] + 0.15:      # le calme est après le mot prononcé
                w["t1"] = round(a2 + 0.05, 3)
            elif b2 < w["t1"] - 0.15:    # le calme est avant le mot
                w["t0"] = round(b2 - 0.05, 3)
            else:
                continue
            fixed += 1
            break
    return fixed


def _gray(src: Path, t: float) -> np.ndarray | None:
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{max(0.0, t):.3f}",
                            "-i", str(src), "-frames:v", "1", "-vf", "scale=96:96,format=gray", "-f", "rawvideo", "-"],
                           capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if len(r.stdout) < 96 * 96:
        return None
    return np.frombuffer(r.stdout[:96 * 96], dtype=np.uint8).reshape(96, 96).astype(np.float32)


def cut_effects(segs: list, src: Path, keep: list | None = None, min_cut: float = 1.5) -> dict:
    """Choisit l'effet de chaque coupe d'un silence long, selon ta position avant / après.
    (Une coupe qui tombe sur un changement de mise en page — média qui arrive, extrait — a déjà sa transition.)"""
    stats = {"cuts": 0, "zoom": 0, "fondu": 0, "page": 0, "gagne": 0.0}
    if keep:
        gaps = [b2[0] - b1[1] for b1, b2 in zip(keep, keep[1:]) if b2[0] - b1[1] >= min_cut]
        stats["page"] = len(gaps)
        stats["cuts"] = len(gaps)
        stats["gagne"] = sum(gaps)
    for s in segs:
        if s.kind not in ("full", "split"):
            continue
        t_out = s.out0
        for prev, at in zip(s.atoms, s.atoms[1:]):
            t_out += round((prev.b - prev.a) * FPS) / FPS
            removed = at.a - prev.b
            if removed < min_cut:
                continue
            if not keep:
                stats["cuts"] += 1
                stats["gagne"] += removed
            stats["page"] -= 1 if keep else 0
            a, b = _gray(src, prev.b - 1.0 / FPS), _gray(src, at.a)
            # écart d'image sur la zone centrale (là où tu es)
            diff = float(np.mean(np.abs(a[16:80, 16:80] - b[16:80, 16:80]))) if a is not None and b is not None else 99.0
            if s.kind == "full" and abs(at.zoom - prev.zoom) > 0.02 and diff < 9:
                stats["zoom"] += 1            # même position : le changement de plan suffit, coupe nette
                continue
            at.xin = 0.24 if diff < 22 else 0.32
            at.xfrom = prev
            stats["fondu"] += 1
            log.info("  fondu doux à %.2f s (écart d'image %.0f)", t_out, diff)
    if stats["cuts"]:
        stats["page"] = max(0, stats["page"])
        log.info("Silences longs : %d coupé(s) (%.0f s gagnées) — %d changement(s) de plan, %d fondu(s) doux, "
                 "%d sur une transition de mise en page", stats["cuts"], stats["gagne"], stats["zoom"], stats["fondu"],
                 stats["page"])
    return stats


HALLU = __import__("re").compile(
    r"amara|sous[- ]?titr|merci d.avoir regard|abonnez[- ]vous|radio[- ]canada|st'? ?501|thanks? for watching|"
    r"subtitles? by|ترجمة|اشتركوا|grazie per la visione|sottotitoli", __import__("re").I)


def drop_phantoms(words: list, quiet: list) -> int:
    """Mots « fantômes » inventés par la transcription pendant un silence (défaut connu de Whisper : « Sous-titres
    réalisés par la communauté d'Amara.org », « Merci d'avoir regardé »…). Un mot n'est retiré que s'il tombe
    entièrement dans un passage où le son est au niveau du bruit de fond, ET qu'il fait partie d'une suite d'au moins
    3 mots dans ce cas, ou d'une formule fantôme connue. Ta vraie parole n'est jamais à ce niveau sonore."""
    if not words or not quiet:
        return 0

    def silent(w):
        d = max(1e-3, w["t1"] - w["t0"])
        cov = sum(max(0.0, min(w["t1"], b) - max(w["t0"], a)) for a, b in quiet)
        return cov >= 0.9 * d
    flags = [silent(w) for w in words]
    drop = set()
    k = 0
    while k < len(words):
        if not flags[k]:
            k += 1
            continue
        j = k + 1
        while j < len(words) and flags[j] and words[j]["t0"] - words[j - 1]["t1"] < 1.0:
            j += 1
        text = " ".join(w["w"] for w in words[k:j])
        if j - k >= 3 or HALLU.search(text):
            drop.update(range(k, j))
        k = j
    if drop:
        log.info("Transcription : %d mot(s) fantôme(s) retiré(s) (inventés pendant un silence) : « %s »", len(drop),
                 " ".join(words[i]["w"] for i in sorted(drop))[:160])
        words[:] = [w for i, w in enumerate(words) if i not in drop]
    return len(drop)


def _voisement(x: np.ndarray, n: int) -> np.ndarray:
    """Par tranche de 20 ms : son VOISÉ (périodique, comme une voix : cordes vocales) ? Autocorrélation normalisée sur
    40 ms, pic entre 75 et 400 Hz. Un clic de souris, une porte, une voiture qui passe (souffle large bande) ne le sont pas."""
    out = np.zeros(n, dtype=bool)
    W, L0, L1 = 320, SR // 400, SR // 75
    pad = np.concatenate([x, np.zeros(W, np.float32)])
    for c0 in range(0, n, 20000):
        c1 = min(n, c0 + 20000)
        idx = (np.arange(c0, c1) * HOP)[:, None] + np.arange(W)[None, :]
        fr = pad[idx]
        fr = fr - fr.mean(axis=1, keepdims=True)
        fr *= np.hanning(W)[None, :].astype(np.float32)
        F = np.fft.rfft(fr, 1024, axis=1)
        ac = np.fft.irfft(F * np.conj(F), axis=1)[:, :L1 + 1]
        r0 = ac[:, 0] + 1e-9
        out[c0:c1] = (ac[:, L0:L1 + 1].max(axis=1) / r0) > 0.45
    return out


def voice_free_fn(src: Path, work: Path, words: list):
    """Fonction (a, b) → True si AUCUNE voix n'est audible entre a et b (secondes).
    Juge par rapport au niveau de TA voix (médiane du son pendant tes mots) : une respiration, un clic, un bruit de
    chaise ou le souffle du micro restent nettement plus bas ; un mot non reconnu par la transcription, lui, est au
    niveau de la voix pendant au moins un quart de seconde → la pause n'est alors PAS considérée comme vide."""
    cache = work / "level.npy"
    cache_v = work / "voiced.npy"
    db = vo = None
    try:
        db = np.load(cache)
        vo = np.load(cache_v)
    except (OSError, ValueError):
        try:
            r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(src), "-vn", "-ac", "1",
                                "-ar", str(SR), "-f", "s16le", "-"], capture_output=True, timeout=1800)
            x = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
            n = len(x) // HOP
            if n > 50:
                db = 20 * np.log10(np.sqrt(np.mean(x[:n * HOP].reshape(n, HOP) ** 2, axis=1) + 1e-12) + 1e-9)
                np.save(cache, db)
                try:
                    vo = _voisement(x, n)
                    np.save(cache_v, vo)
                except Exception as e:  # noqa: BLE001
                    log.warning("analyse du voisement impossible (%s) : bruits jugés comme avant", e)
                    vo = None
        except (OSError, subprocess.SubprocessError):
            db = None
    if db is None or not words:
        return None
    fps = SR / HOP
    idx = np.zeros(len(db), dtype=bool)
    for w in words:
        idx[int(w["t0"] * fps):int(w["t1"] * fps) + 1] = True
    if idx.sum() < 50:
        return None
    voice = float(np.median(db[idx]))
    thr = voice - 15.0
    log.info("Silences : niveau de ta voix %.0f dB → pause « vide » si rien au-dessus de %.0f dB plus de 0,25 s", voice, thr)

    if vo is not None and len(vo) != len(db):
        vo = None
    if vo is not None:
        log.info("Silences : bruits sans voix (clic, porte, voiture, moto qui passe) reconnus dans tes pauses → coupés comme du silence")

    def free(a: float, b: float) -> bool:
        i0, i1 = max(0, int(a * fps)), min(len(db), int(b * fps))
        if i1 - i0 < 3:
            return False
        loud = db[i0:i1] >= thr
        if vo is not None:
            # au niveau de ta voix MAIS sans voix : bruit (clic, porte, voiture…) → ne compte pas comme une voix
            loud = loud & vo[i0:i1]
            # son périodique long et régulier (moteur de moto, de scooter) : une voix monte et descend sans cesse
            k = 0
            while k < len(loud):
                if loud[k]:
                    j = k
                    while j < len(loud) and loud[j]:
                        j += 1
                    if (j - k) * HOP / SR >= 1.2 and float(np.std(db[i0 + k:i0 + j])) < 3.0:
                        loud[k:j] = False
                    k = j
                else:
                    k += 1
        if loud.mean() > 0.10:
            return False
        run_ = best = 0
        for v in loud:
            run_ = run_ + 1 if v else 0
            best = max(best, run_)
        return best * HOP / SR < 0.25
    free.bruits = vo is not None        # le montage peut couper les pauses bruitées (bruit reconnu comme non vocal)
    return free


# ------------------------------------------------------------------ garde anti « première lettre mangée »
ENV_SR = 16000
ENV_HOP = 160      # 10 ms


def sound_env(src: Path, work: Path) -> dict | None:
    """Énergie du son toutes les 10 ms : globale ET aigus (là où vivent les « s », « ch », « f », « t » — des sons
    faibles en volume, souvent pris pour du silence). Sert à vérifier chaque coupe à l'oreille, pas seulement
    d'après les horodatages de la transcription (souvent en retard de 0,1 à 0,3 s sur une consonne après une pause).
    Mis en cache. None si l'analyse est impossible (le montage se fait alors comme avant)."""
    cache = work / "sound_env.npz"
    try:
        z = np.load(cache)
        return {k: (z[k] if z[k].ndim else float(z[k])) for k in z.files}
    except (OSError, ValueError):
        pass
    try:
        p = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(src), "-vn", "-ac", "1",
                              "-ar", str(ENV_SR), "-f", "s16le", "-"], stdout=subprocess.PIPE)
        bb, hf, tail = [], [], np.zeros(2, np.float32)
        blk = ENV_HOP * 6000                       # 60 s par bloc : mémoire faible même pour 2 h
        while True:
            raw = p.stdout.read(blk * 2)
            if not raw:
                break
            x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            n = len(x) // ENV_HOP
            if n == 0:
                break
            x = x[:n * ENV_HOP]
            d2 = np.diff(np.concatenate([tail, x]), n=2)  # double différence : aigus fortement mis en avant
            tail = x[-2:]
            bb.append(20 * np.log10(np.sqrt(np.mean(x.reshape(n, ENV_HOP) ** 2, axis=1)) + 1e-9))
            hf.append(20 * np.log10(np.sqrt(np.mean(d2[:n * ENV_HOP].reshape(n, ENV_HOP) ** 2, axis=1)) + 1e-9))
        p.wait(timeout=60)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.warning("analyse fine du son impossible : %s", e)
        return None
    if not bb:
        return None
    bb, hf = np.concatenate(bb), np.concatenate(hf)
    if len(bb) < 200:
        return None
    out = {"bb": bb, "hf": hf, "fps": float(ENV_SR / ENV_HOP)}
    for k in ("bb", "hf"):
        lo, hi = float(np.percentile(out[k], 10)), float(np.percentile(out[k], 90))
        out[k + "_thr"] = lo + max(6.0 if k == "bb" else 8.0, 0.22 * (hi - lo))
    try:
        np.savez(cache, **out)
    except OSError:
        pass
    return out


def active_frames(env: dict) -> np.ndarray:
    """True quand un son de parole est présent (voyelle OU consonne aiguë), au-dessus du bruit de fond."""
    if "_act" not in env:
        env["_act"] = (env["bb"] > env["bb_thr"]) | (env["hf"] > env["hf_thr"])
    return env["_act"]


def guard_cuts(keep: list, env: dict | None, min_start: float = 0.0, back: float = 0.6, fwd: float = 0.5,
               pad: float = 0.05) -> tuple[list, int]:
    """Chaque reprise après une coupe démarre AVANT le premier son réel (et chaque fin de morceau va jusqu'au bout du
    dernier son), d'après l'oreille et non plus seulement la transcription. Jamais plus de 0,6 s en arrière ni 0,5 s
    en avant, jamais par-dessus le morceau voisin. Retourne (plages, nombre de coupes corrigées)."""
    if not env or not keep:
        return keep, 0
    from .config import FPS
    from .util import q
    act = active_frames(env)
    fps, n = env["fps"], len(act)
    fr = lambda t: max(0, min(n - 1, int(t * fps)))  # noqa: E731
    out = [list(r) for r in keep]
    moved = 0
    for i, r in enumerate(out):
        a, b = r
        prev_b = out[i - 1][1] if i > 0 else max(0.0, min_start)
        # début : on recule tant qu'il y a du son juste avant (début de mot ou consonne)
        j, lo = fr(a) - 1, fr(max(prev_b, a - back))
        if j >= lo and act[j]:
            while j >= lo and act[j]:
                j -= 1
            na = (j + 1) / fps - pad if j >= lo else a - 0.12   # son continu : petit recul de sécurité
            na = max(prev_b, min_start if i == 0 else prev_b, na)
            if na < a - 1e-3:
                r[0] = q(na)
                moved += 1
        # fin : on va jusqu'au bout du son en cours (fin de mot)
        nxt_a = keep[i + 1][0] if i + 1 < len(keep) else env["bb"].size / fps
        j, hi = fr(b), fr(min(nxt_a, b + fwd))
        if j < hi and act[j]:
            while j < hi and act[j]:
                j += 1
            nb = min(j / fps + pad, nxt_a) if j < hi else min(b + 0.12, nxt_a)
            if nb > b + 1e-3:
                r[1] = q(nb)
                moved += 1
    # jamais de chevauchement : deux morceaux qui se touchent restent bord à bord (aucune perte, aucun doublon)
    for i in range(1, len(out)):
        if out[i][0] < out[i - 1][1]:
            out[i][0] = out[i - 1][1]
    return [(a, b) for a, b in out if b - a >= 2 / FPS], moved
