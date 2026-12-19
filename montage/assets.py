"""Récupération des médias : tes pièces jointes, photos libres de droits (Wikimedia Commons), extraits vidéo et
articles trouvés par Vid-o-presse-finder. Tout est gratuit ; chaque échec est simplement ignoré (le montage continue)."""
from __future__ import annotations

import csv
import html
import io
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import requests

from .config import FPS, SAMPLE_RATE, SIZE
from .transcribe import sentences, transcribe
from .util import IMAGE_EXT, VIDEO_EXT, frames, probe, q, run

log = logging.getLogger("montage.assets")
UA = {"User-Agent": "Montage-LV-final/1.0 (montage video automatique; https://github.com/MaxMcNeil)"}


# ------------------------------------------------------------------ pièces jointes
def list_attachments(folder: Path) -> list[dict]:
    out = []
    if not folder.is_dir():
        return out
    for p in sorted(folder.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        kind = "image" if ext in IMAGE_EXT else ("video" if ext in VIDEO_EXT else None)
        if kind:
            out.append({"id": f"{'img' if kind == 'image' else 'vid'}{len([o for o in out if o['kind'] == kind]) + 1}",
                        "kind": kind, "name": p.name, "path": str(p)})
    return out


def _jpeg_bytes(img, max_side=1024) -> bytes:
    im = img.copy()
    im.thumbnail((max_side, max_side))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=85)
    return b.getvalue()


BLOCKED_RE = re.compile(
    r"you have been blocked|access denied|acc[eè]s refus[ée]|attention required|verify you are (a )?human|"
    r"are you a robot|captcha|cloudflare ray id|403 forbidden|error 40[34]|erreur 40[34]|page not found|"
    r"page introuvable|enable javascript and cookies|just a moment\.\.\.|unusual traffic|"
    r"vous avez [ée]t[ée] bloqu|this site can.t be reached|err_[a-z_]+", re.I)


def error_page(path: str) -> str:
    """Texte lu (OCR, sans IA) qui prouve que l'image est une PAGE D'ERREUR (site qui bloque la capture, 404,
    captcha…) ; '' sinon, ou si l'OCR n'est pas disponible. Une telle image n'est JAMAIS montée."""
    import shutil
    if not shutil.which("tesseract"):
        return ""
    try:
        r = subprocess.run(["tesseract", str(path), "-", "--psm", "3"], capture_output=True, text=True, timeout=60)
        txt = r.stdout or ""
        hits = BLOCKED_RE.findall(txt)
        m = BLOCKED_RE.search(txt)
        # une page d'erreur est courte ; un VRAI article qui parle de « captcha » est long : jamais rejeté pour ça
        if m and (len(txt) < 1500 or len(hits) >= 2):
            return m.group(0)
        # fenêtre de cookies / consentement par-dessus l'article : au moins 3 de ses formules (lecture tolérante)
        low = txt.lower()
        keys = {"ookie": r"o[op]kie", "protection": r"protection", "donnees": r"donn.{1,2}es",
                "accep": r"accep|accop|scept", "refus": r"refus|retut", "partenaires": r"partenaires",
                "consent": r"consent", "choix": r"vos choix", "param": r"param.{1,2}tr", "sans": r"continuer sans",
                "traceurs": r"traceurs", "veil": r"veil", "compte": r"un compte"}
        found = [k for k, rx in keys.items() if re.search(rx, low)]
        return "fenêtre de cookies" if len(found) >= 3 else ""
    except Exception:  # noqa: BLE001
        return ""


def static_edges(path: str, dur: float) -> tuple[float, float]:
    """(début utile, fin utile) d'une vidéo jointe, SANS IA : une image fixe (carte-titre de la chaîne, vignette,
    écran « abonnez-vous ») au début ou à la fin, suivie / précédée d'un changement de plan net, est sautée.
    Exemple : « Lescure accuse le RN… » posé sur une photo de l'Assemblée avant le vrai reportage."""
    import numpy as np
    head, tail = 0.0, dur

    def frames(ss: float, t: float):
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, ss):.2f}", "-t", f"{t:.2f}", "-i", path,
                            "-vf", "fps=4,scale=64:36,format=gray", "-f", "rawvideo", "-"], capture_output=True,
                           timeout=120)
        a = np.frombuffer(r.stdout, np.uint8)
        n = a.size // (64 * 36)
        return a[:n * 64 * 36].reshape(n, 36, 64).astype(np.float32) if n > 4 else None

    def first_cut(f, from_end=False):
        d = np.abs(np.diff(f, axis=0)).mean(axis=(1, 2))           # mouvement entre deux images (0,25 s)
        idx = range(len(d) - 1, -1, -1) if from_end else range(len(d))
        for i in idx:
            if d[i] > 22:                                          # changement de plan net
                still = d[i + 1:] if from_end else d[:i]
                live = d[:i] if from_end else d[i + 1:]
                ms = float(np.median(still)) if len(still) else 99.0
                ml = float(np.median(live)) if len(live) else 0.0
                # ≥ 1,5 s et ≤ 12 s quasi immobile de ce côté, nettement plus vivant de l'autre : une carte-titre,
                # pas un plan calme de reportage (jamais de vrai contenu sauté)
                if 6 <= len(still) <= 48 and ms < 1.8 and ml > max(2.5, 2.5 * ms):
                    return i
                return None
        return None
    try:
        if dur > 12:
            f = frames(0, min(25.0, dur / 2))
            if f is not None:
                i = first_cut(f)
                if i is not None:
                    head = (i + 1) / 4.0 + 0.1
            f = frames(max(0.0, dur - 25.0), 25.0)
            if f is not None:
                i = first_cut(f, from_end=True)
                if i is not None:
                    tail = max(head + 3.0, dur - 25.0 + i / 4.0 - 0.1)
    except Exception as e:  # noqa: BLE001 - jamais bloquant
        log.info("début/fin fixes de %s non mesurés : %s", path, e)
    return head, tail


_CONV = re.compile(r"^(?:\d{2}_)?[pva]\d{2,4}[_-](.+)$", re.I)


def _subject_words(filename: str) -> list[str]:
    """Sujet écrit dans ton nom de fichier (« 22_v103_chirac_1995_fracture_sociale.mp4 » → chirac 1995 fracture
    sociale) ; [] si le nom ne suit pas la convention p/v/a + numéro (nom d'appareil, de téléchargement…)."""
    m = _CONV.match(filename.rsplit(".", 1)[0])
    if not m:
        return []
    t = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", m.group(1))
    return [w for w in re.split(r"[_\-\s]+", t) if w]


def subject_labels(ai, att: list, lang: str) -> None:
    """Légende = le SUJET de ton nom de fichier, simplement mis en forme (majuscules, accents) par l'IA en UNE seule
    demande pour tous les fichiers, et vérifiée mot à mot : rien d'ajouté, rien d'inventé (jamais « un enfant », « son
    lapin »…). Sans IA ou réponse douteuse : le nom de fichier lui-même, proprement écrit."""
    import unicodedata as _u
    n = lambda t: _u.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()  # noqa: E731
    todo = [(a, _subject_words(a["name"])) for a in att if len(_subject_words(a["name"])) >= 1]
    if not todo:
        return
    out = {}
    if ai and getattr(ai, "ok", False):
        lst = "\n".join(f"[{k}] {' '.join(w)}" for k, (_, w) in enumerate(todo))
        try:
            j = ai.json(f"Mets en forme chaque sujet en courte légende (langue « {lang} ») : majuscules aux noms propres, "
                        f"accents, ponctuation (virgule, deux-points), au plus « de », « à », « la », « le », « les ». N'AJOUTE AUCUNE information, aucun "
                        f"prénom, aucun détail. Ex : « mitterrand 10 mai 1981 victoire » → « Mitterrand, 10 mai 1981 : "
                        f"la victoire ».\n{lst}\nRéponds en JSON : {{\"labels\": [{{\"n\": 0, \"l\": \"…\"}}]}}")
            for x in ((j or {}).get("labels") or []) if isinstance(j, dict) else []:
                if isinstance(x, dict) and str(x.get("n", "")).isdigit():
                    out[int(x["n"])] = " ".join(str(x.get("l") or "").split())[:70]
        except Exception as e:  # noqa: BLE001
            log.warning("légendes depuis les noms de fichiers : %s", e)
    # seuls petits mots permis : ceux qui ne changent pas le sens (« rues, bois » ne devient jamais « rues EN bois »)
    stop = {"de", "du", "des", "la", "le", "les", "l", "d", "a"}
    for k, (a, words) in enumerate(todo):
        lab = out.get(k, "")
        need = {n(w) for w in words}
        got = set(re.findall(r"[a-z0-9]+", n(lab)))
        extra = got - need - stop
        if not lab or not need <= got or len(extra) > 0:
            person = bool(re.match(r"^(?:\d{2}_)?p\d", a["name"], re.I))       # p… = une personne : « Le Pen »
            pretty = " ".join((w[:1].upper() + w[1:]) if person else w for w in words)
            lab = pretty[:1].upper() + pretty[1:]
        a["label"] = lab[:70]
        a["label_sure"] = True   # sujet de TON nom de fichier : prioritaire partout (photos, extraits)


BLOCKED: list = []   # pièces jointes refusées (pages d'erreur), pour PLAN.md


def describe_attachments(att: list, ai, work: Path, lang: str) -> None:
    """Décrit chaque pièce jointe (IA qui regarde l'image) ; transcrit les vidéos jointes."""
    from .panels import open_image
    for a in att:
        img = None
        if a["kind"] == "image":
            img = open_image(a["path"])
            if img is None:
                a["broken"] = True
                continue
            a["w"], a["h"] = img.size
            why = error_page(a["path"])
            if why:   # capture ratée (« Sorry, you have been blocked »…) : jamais affichée
                a["broken"] = True
                BLOCKED.append(f"« {a['name']} » est une page d'erreur (« {why} ») : non montée — refais la capture "
                               "ou mets une autre image")
                log.warning("pièce jointe %s : page d'erreur lue dans l'image (« %s ») → non montée", a["name"], why)
                continue
        else:
            try:
                info = probe(a["path"])
                a["duration"] = info["duration"]
                a["has_audio"] = info["audio"]
                if info["audio"]:
                    try:
                        t = transcribe(Path(a["path"]), work, None, tag=a["id"])
                        a["lang"] = t.get("lang")
                        a["sentences"] = [{"t0": s["t0"], "t1": s["t1"], "text": s["text"]}
                                          for s in sentences(t["words"])]
                    except Exception as e:  # noqa: BLE001 - ta vidéo reste utilisée, simplement sans ses paroles
                        log.warning("vidéo jointe %s : transcription impossible (%s) → utilisée quand même, sans "
                                    "ses paroles", a["name"], e)
                        a["sentences"] = []
                # carte-titre / vignette fixe au début (ou écran de fin) : sautée, même sans IA
                h_, t_ = static_edges(a["path"], info["duration"])
                if h_ > 0.5:
                    a["head_skip"] = max(a.get("head_skip", 0.0), h_)
                    log.info("vidéo jointe %s : image fixe au début (carte-titre) → passée (%.1f s)", a["name"], h_)
                if t_ < info["duration"] - 0.5:
                    a["tail_cut"] = t_
                    a["duration"] = t_          # jamais monté au-delà (écran de fin, « abonnez-vous »)
                    log.info("vidéo jointe %s : image fixe à la fin → coupée à %.1f s", a["name"], t_)
                # image décrite : au milieu de la 1re VRAIE phrase (jamais le générique / jingle du début)
                real = [x for x in a.get("sentences") or [] if len(x["text"].split()) >= 4]
                t_fr = (real[0]["t0"] + real[0]["t1"]) / 2 if real else min(info["duration"] * 0.3, 20.0)
                fr = work / f"{a['id']}_frame.jpg"
                run(["ffmpeg", "-y", "-ss", f"{max(0.0, min(t_fr, info['duration'] - 0.2)):.2f}", "-i", a["path"],
                     "-frames:v", "1", fr])
                img = open_image(fr)
                if info["duration"] <= 0 or not info.get("video"):
                    raise ValueError("pas d'image vidéo lisible")
            except Exception as e:  # noqa: BLE001
                log.warning("vidéo jointe illisible %s : %s", a["name"], e)
                a["broken"] = True
                continue
        if img is not None and ai and ai.ok:
            j = ai.json(
                f"Décris cette {'image' if a['kind'] == 'image' else 'image tirée d’une vidéo'} (fichier « {a['name']} ») "
                f"pour un monteur vidéo."
                + (f" Paroles du début de la vidéo : « {' '.join(x['text'] for x in (a.get('sentences') or [])[:4])[:500]} »."
                   if a["kind"] != "image" and a.get("sentences") else "")
                + " Réponds en JSON : "
                f"{{\"description\": \"ce que l'on voit, en une phrase (personnes "
                f"reconnaissables si leur nom est écrit ou évident, lieu, objet, document, texte lisible)\", "
                f"\"label\": \"légende de 2 à 6 mots en langue « {lang} »"
                + (" : le SUJET de la vidéo (qui parle, quel événement, quelle date — aide-toi du nom du fichier et de "
                   "ses paroles ci-dessus), JAMAIS un détail de l'image (un enfant, une foule, un décor)"
                   if a["kind"] != "image" else "") + f"\", \"document\": true si c'est une capture d'écran, "
                f"un document, un logo ou un graphique (à ne pas rogner), \"zone\": SEULEMENT pour une capture d'écran ou un document, "
                f"le cadre du CONTENU UTILE en pourcentages de l'image [gauche, haut, droite, bas] (ex. [0, 8, 100, 72]) : le "
                f"tweet, l'article, le message, le chiffre, le graphique dont on parle — SANS la barre d'état du téléphone "
                f"(heure, batterie), la barre de navigation, la barre d'adresse du navigateur, les menus et boutons de "
                f"l'appli, les publicités et les marges vides ; [0, 0, 100, 100] si tout est utile, \"generique\": true si c'est un générique, un "
                f"jingle, une intro ou un logo animé de chaîne, un écran « abonnez-vous » (pas un vrai contenu)}}",
                image=("image/jpeg", _jpeg_bytes(img)), media_key=f"v3|{a['name']}|{os.path.getsize(a['path'])}")
            if isinstance(j, dict):
                a["description"] = str(j.get("description") or "")[:400]
                a["label"] = str(j.get("label") or "")[:60]
                a["contain"] = bool(j.get("document"))
                z = j.get("zone")
                try:                                   # zone utile d'une capture : gardée si elle a du sens
                    z = [max(0.0, min(100.0, float(v))) for v in z][:4] if isinstance(z, list) and len(z) == 4 else None
                    if z and z[2] - z[0] >= 25 and z[3] - z[1] >= 15 and (z[2] - z[0]) * (z[3] - z[1]) < 9600:
                        a["zone"] = z
                except (TypeError, ValueError):
                    pass
                if a["kind"] != "image" and j.get("generique"):   # générique / jingle : jamais monté
                    a["head_skip"] = min(a.get("duration", 0) * 0.25, 15.0)
                    log.info("vidéo jointe %s : générique au début → passé (%.0f s)", a["name"], a["head_skip"])
    att[:] = [a for a in att if not a.get("broken")]
    subject_labels(ai, att, lang)   # légende = le sujet écrit dans ton nom de fichier (jamais un détail de l'image)


# ------------------------------------------------------------------ Wikimedia Commons (photos libres)
def _get(url, params=None, timeout=20):
    try:
        r = requests.get(url, params=params, headers=UA, timeout=timeout)
        if r.status_code == 200:
            return r
    except requests.RequestException:
        pass
    return None


def _strip(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _commons_file(name: str) -> dict | None:
    r = _get("https://commons.wikimedia.org/w/api.php", {
        "action": "query", "format": "json", "titles": f"File:{name}", "prop": "imageinfo",
        "iiprop": "url|extmetadata|size|mime", "iiurlwidth": 1600})
    if not r:
        return None
    for p in (r.json().get("query", {}).get("pages") or {}).values():
        ii = (p.get("imageinfo") or [None])[0]
        if not ii or "missing" in p and p.get("imagerepository") != "shared":
            continue
        meta = ii.get("extmetadata") or {}
        artist = _strip((meta.get("Artist") or {}).get("value", ""))[:60]
        lic = _strip((meta.get("LicenseShortName") or {}).get("value", ""))[:30]
        return {"url": ii.get("thumburl") or ii.get("url"), "credit": " / ".join(x for x in (artist, lic) if x),
                "w": ii.get("width", 0), "h": ii.get("height", 0)}
    return None


def _relevant(fname: str, title: str, query: str) -> bool:
    """L'image d'un article Wikipédia n'est pas toujours celle du sujet (ex. article « RQTH » illustré par la photo
    d'un conseil départemental). On exige qu'un mot du sujet figure dans le nom du fichier. L'image officielle
    Wikidata (P18), elle, est toujours celle du sujet."""
    from .util import norm
    stop = {"de", "la", "le", "les", "des", "du", "et", "en", "the", "of", "and", "pour", "sur", "file", "jpg", "png",
            "svg", "jpeg", "logo"}
    words = {w for w in norm(f"{title} {query}").split() if len(w) > 2 and w not in stop}
    fn = set(norm(re.sub(r"\.[a-z]+$", "", fname, flags=re.I).replace("_", " ")).split())   # noms Commons : « A_B.jpg »
    return bool(words & fn)


def _title_names(title: str, query: str) -> bool:
    """Le titre de la page nomme-t-il bien le sujet cherché ? Tous les mots significatifs de la requête doivent y être
    (accents / casse ignorés). « Pegasus (logiciel espion) » nomme « Pegasus » ; « Adrien Quatennens » non."""
    from .util import norm
    stop = {"de", "la", "le", "les", "des", "du", "et", "en", "the", "of", "and", "pour", "sur", "l", "d", "a", "un",
            "une", "au", "aux"}
    q_ = [w for w in norm(query).split() if len(w) > 1 and w not in stop]
    t_ = set(norm(title).split())
    return bool(q_) and all(w in t_ or any(x.startswith(w) or w.startswith(x) for x in t_ if len(x) > 3) for w in q_)


def wiki_image(query: str, langs: list[str], dest: Path, role: str = "", personne: bool | None = None) -> dict | None:
    """PHOTO DE PRESSE la plus proche de ce que tu dis (jamais Wikipédia / Wikimedia : montage/photo_presse.py).
    Le nom est gardé pour ne rien casser chez les appelants."""
    if zero_risque():
        return None
    from .photo_presse import photo_presse
    return photo_presse(query, (langs or ["fr"])[0] or "fr", dest, personne=personne, role=role)


def _ancienne_wiki_image(query: str, langs: list[str], dest: Path) -> dict | None:   # plus utilisée (Wikimedia)
    """Photo libre de droits de l'article Wikipédia (image principale, ou P18 Wikidata). Seules les images hébergées
    sur Wikimedia Commons (licences libres) sont utilisées ; le crédit est affiché sous la photo."""
    if not query:
        return None
    for lang in dict.fromkeys([x for x in langs if x] + ["en"]):
        base = f"https://{lang}.wikipedia.org/w/api.php"
        title = query
        for attempt in range(2):
            r = _get(base, {"action": "query", "format": "json", "redirects": 1, "titles": title,
                            "prop": "pageimages|pageprops", "piprop": "name", "ppprop": "wikibase_item|disambiguation"})
            if not r:
                break
            pages = list((r.json().get("query", {}).get("pages") or {}).values())
            page = pages[0] if pages else {}
            if "missing" in page or (page.get("pageprops") or {}).get("disambiguation") is not None:
                if attempt == 0:
                    s = _get(base, {"action": "query", "format": "json", "list": "search", "srsearch": query, "srlimit": 5})
                    hits = (s.json().get("query", {}).get("search") or []) if s else []
                    # recherche dans le TEXTE des articles : le 1er résultat peut être un article qui parle du sujet
                    # (ex. « Pegasus » → page d'un homme politique visé) → seul un titre qui NOMME le sujet est accepté
                    ok_hits = [h for h in hits if _title_names(h.get("title", ""), query)]
                    if ok_hits:
                        title = ok_hits[0]["title"]
                        continue
                break
            names = []
            if attempt == 1 and not _title_names(page.get("title", ""), query):
                break                     # page trouvée par recherche qui ne nomme pas le sujet : aucune photo plutôt qu'une fausse
            if page.get("pageimage") and _relevant(page["pageimage"], page.get("title", ""), query):
                names.append(page["pageimage"])  # image d'illustration : gardée seulement si elle parle du sujet
            qid = (page.get("pageprops") or {}).get("wikibase_item")
            if qid:
                w = _get("https://www.wikidata.org/w/api.php", {"action": "wbgetclaims", "format": "json", "entity": qid,
                                                                 "property": "P18"})
                for c in ((w.json().get("claims") or {}).get("P18") or []) if w else []:
                    v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                    if v and v.replace(" ", "_") not in [n.replace(" ", "_") for n in names]:
                        names.append(v)
            for n in names:
                info = _commons_file(n)
                if not info or not info.get("url"):
                    continue
                img = _get(info["url"], timeout=40)
                if not img or len(img.content) < 5000:
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(img.content)
                return {"path": str(dest), "credit": f"{info['credit']} · Wikimedia Commons".strip(" ·/"),
                        "title": page.get("title", query)}
            break
    return None


# ------------------------------------------------------------------ Vid-o-presse-finder
def press_search(p: dict, lang: str, work: Path, minutes: float = 9.0, quota_file: Path | None = None,
                 light: bool = False) -> dict:
    """Lance une recherche Vid-o-presse-finder (processus séparé, limité dans le temps). Retourne clips + articles.
    quota_file : copie privée de l'état des quotas (recherches en parallèle), refusionnée ensuite."""
    out = work / "press"
    sid = f"s{abs(hash((p['target'], p['claim']))) % 10_000:04d}"
    langs = p.get("langs") or ""
    langs = ",".join(dict.fromkeys([x.strip() for x in f"{lang},{langs},en".split(",") if x.strip()]))[:20]
    cmd = [sys.executable, "-m", "quote_finder", "--target", p["target"], "--claim", p.get("claim", ""),
           "--type", p.get("type") if p.get("type") in ("personne", "pays", "entite", "sujet") else "auto",
           "--speakers", "auto",
           # soupçons / rumeurs : toutes les voix
           "--authority", "moyenne" if p.get("type") == "personne" else "toutes",
           "--max-videos", "4" if light else "8", "--max-articles", "6" if light else "10",
           *(["--light"] if light else []),
           "--langs", langs, "--max-minutes", str(minutes), "--out", str(out), "--batch-id", "lot", "--search-id", sid]
    log.info("Recherche presse : %s | %s", p["target"], p.get("claim", ""))
    res = {"clips": [], "articles": [], "posts": [], "error": "", "social": {}}
    try:
        env = dict(os.environ)
        if quota_file:
            env["QF_QUOTA_FILE"] = str(quota_file)
        if light:   # plafond de demandes à l'IA pour CETTE recherche (recherche légère)
            from .config import LIGHT_BUDGET
            env["QF_LLM_BUDGET"] = str(LIGHT_BUDGET)
        r = subprocess.run(cmd, timeout=minutes * 60 + 240, capture_output=True, text=True, env=env)
        if r.returncode not in (0,):
            tail = [x for x in (r.stderr or "").strip().splitlines() if x.strip()][-3:]
            res["error"] = {2: "aucune clé IA (secret GEMINI_API_KEYS)", 3: "IA indisponible pour préparer la recherche",
                            4: "erreur interne de la recherche"}.get(r.returncode, f"code {r.returncode}")
            log.warning("recherche presse « %s » : %s — %s", p["target"], res["error"], " | ".join(tail)[-300:])
    except subprocess.TimeoutExpired:
        res["error"] = "trop longue : arrêtée"
        log.warning("recherche presse « %s » arrêtée (temps dépassé)", p["target"])
    except (subprocess.SubprocessError, OSError) as e:
        res["error"] = f"interrompue ({type(e).__name__})"
        log.warning("recherche presse interrompue : %s", e)
    d = out / "lot" / sid
    try:
        res["clips"] = json.loads((d / "montage.json").read_text(encoding="utf-8")).get("clips", [])
    except (OSError, ValueError):
        pass
    try:
        with open(d / "articles.csv", encoding="utf-8-sig") as f:
            res["articles"] = list(csv.DictReader(f))
    except OSError:
        pass
    from .finder import read_posts
    res["posts"] = read_posts([d / "posts.csv"]) if (d / "posts.csv").exists() else []
    try:
        res["social"] = ((json.loads((d / "results.json").read_text(encoding="utf-8")).get("plan") or {})
                         .get("diag") or {}).get("social") or {}
    except (OSError, ValueError):
        pass
    if not res["error"] and (d / "ERREUR.txt").exists():
        res["error"] = (d / "ERREUR.txt").read_text(encoding="utf-8", errors="replace").strip().splitlines()[0][:160]
    log.info("  → %d extrait(s) vidéo, %d article(s), %d message(s) Telegram/Reddit%s", len(res["clips"]),
             len(res["articles"]), len(res["posts"]), f" — ⚠ {res['error']}" if res["error"] else "")
    return res


def zero_risque() -> bool:
    """ZÉRO RISQUE (exigence absolue) : sans IA de vérification (quota épuisé, clé absente, panne) — ou si ZERO_RISQUE=oui —
    AUCUNE image ni vidéo venue du web : le montage n'utilise que les cartes, chiffres, citations, graphiques, effets et
    animations fabriqués à partir du texte. Jamais une photo ou un extrait qu'on n'a pas pu contrôler."""
    if os.environ.get("ZERO_RISQUE", "").strip().lower() in ("oui", "1", "true", "yes"):
        return True
    from . import photo_presse as _pp
    return _pp.VERIF is None or not getattr(_pp.VERIF, "ok", False)


def _image_sure(path: str | None) -> str | None:
    """Image d'article / vignette : gardée seulement si l'IA confirme qu'AUCUN visage n'y domine (on ignore qui c'est)."""
    if not path:
        return None
    from . import photo_presse as _pp
    ok = _pp._sans_visage(Path(path))
    if ok is not True:
        log.info("  image du web écartée (%s)", "visage non vérifié" if ok is False else "vérification impossible")
        return None
    return path


def og_image(url: str, dest: Path) -> str | None:
    if zero_risque():
        return None
    return _image_sure(_og_image(url, dest))


def _og_image(url: str, dest: Path) -> str | None:
    r = _get(url, timeout=20)
    if not r:
        return None
    m = re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)', r.text, re.I) \
        or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)', r.text, re.I)
    if not m:
        return None
    src = html.unescape(m.group(1))
    if src.startswith("//"):
        src = "https:" + src
    img = _get(src, timeout=30)
    if not img or len(img.content) < 8000:
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(img.content)
    return str(dest)


def thumbnail(c: dict, dest: Path) -> str | None:
    """Vignette de la vidéo source (YouTube : toujours accessible, même quand la vidéo est bloquée)."""
    if zero_risque():
        return None
    vid = c.get("video_id") or ""
    if c.get("platform") == "youtube" or "youtu" in (c.get("source_url") or ""):
        for q_ in ("maxresdefault", "sddefault", "hqdefault"):
            r = _get(f"https://i.ytimg.com/vi/{vid}/{q_}.jpg", timeout=20)
            if r and len(r.content) > 6000:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(r.content)
                return _image_sure(str(dest))
        return None
    return og_image(c.get("source_url", ""), dest)


def download_section(url: str, a: float, b: float, dest: Path) -> Path | None:
    """Télécharge uniquement le passage [a, b] (yt-dlp). YouTube bloque souvent les serveurs GitHub : plusieurs façons
    de se présenter sont essayées (et tes cookies / ton proxy si tu les as mis en secrets)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    base = [sys.executable, "-m", "yt_dlp", "--no-warnings", "--no-playlist", "--download-sections", f"*{a:.2f}-{b:.2f}",
            "--force-keyframes-at-cuts", "-f", "bv*[height<=1080]+ba/b[height<=1080]/b", "--merge-output-format", "mp4",
            "-o", f"{dest}.%(ext)s"]
    if os.environ.get("YT_PROXY_URL") and "youtu" in url:
        base += ["--proxy", os.environ["YT_PROXY_URL"]]
    ck = os.environ.get("YT_COOKIES_FILE")
    if ck and os.path.exists(ck) and os.path.getsize(ck) > 50:  # cookies d'un compte YouTube : passe le blocage « bot »
        base += ["--cookies", ck]
    variants = [[]]
    if "youtu" in url:
        variants += [["--extractor-args", "youtube:player_client=tv"], ["--extractor-args", "youtube:player_client=mweb"]]
        warp = os.environ.get("WARP_PROXY")   # Cloudflare WARP (préparé par le workflow) : YouTube voit une autre adresse
        if warp:
            variants += [["--proxy", warp], ["--proxy", warp, "--extractor-args", "youtube:player_client=tv"]]
    last = "?"
    for v in variants:
        for f in dest.parent.glob(dest.name + ".*"):
            f.unlink()
        try:
            r = subprocess.run(base + v + [url], capture_output=True, text=True, timeout=240)
            last = ((r.stderr or "").strip().splitlines() or ["?"])[-1][:160]
        except (subprocess.SubprocessError, OSError) as e:
            last = str(e)
            continue
        f = next(iter(p for p in dest.parent.glob(dest.name + ".*") if not p.name.endswith(".part")), None)
        if f is not None and f.stat().st_size > 20_000:
            return f
        if "not a bot" not in last.lower() and "sign in" not in last.lower() and "403" not in last:
            break  # autre erreur (vidéo supprimée…) : inutile d'insister
    if "youtu" not in url:   # Telegram, Reddit, médias : vidéo courte entière puis coupe exacte (certains refusent les sections)
        full = dest.parent / (dest.name + "_full")
        for f in dest.parent.glob(full.name + ".*"):
            f.unlink()
        try:
            r = subprocess.run([sys.executable, "-m", "yt_dlp", "--no-warnings", "--no-playlist", "--max-filesize", "400M",
                                "-f", "bv*[height<=1080]+ba/b[height<=1080]/b", "--merge-output-format", "mp4",
                                "-o", f"{full}.%(ext)s", url], capture_output=True, text=True, timeout=300)
            last = ((r.stderr or "").strip().splitlines() or [last])[-1][:160]
            g = next(iter(p for p in dest.parent.glob(full.name + ".*") if not p.name.endswith(".part")), None)
            if g is not None and g.stat().st_size > 20_000:
                out = dest.parent / (dest.name + ".mp4")
                rr = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a:.2f}", "-i", str(g), "-t", f"{max(1.0, b - a):.2f}",
                                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "160k",
                                     str(out)], capture_output=True, text=True, timeout=300)
                g.unlink(missing_ok=True)
                if rr.returncode == 0 and out.exists() and out.stat().st_size > 20_000:
                    return out
        except (subprocess.SubprocessError, OSError) as e:
            last = str(e)
    log.warning("téléchargement refusé (%s) : %s", url, last)
    return None



# ------------------------------------------------------------------ extraits insérés (pendant tes silences)
def choose_bounds(sents: list, want0: float, want1: float, maxd: float, dur: float) -> tuple[float, float]:
    """Début et fin sur des phrases complètes (jamais de phrase amputée), au plus maxd secondes (souplesse si une
    seule phrase est plus longue)."""
    if not sents:
        a = max(0.0, want0)
        b = min(dur, want1 if want1 > a + 2 else a + maxd)
        return a, min(b, a + maxd)
    # jamais un générique, un jingle ou un nom de chaîne chanté : on commence sur une vraie phrase (4 mots ou plus)
    first = next((s for s in sents if s["t0"] >= want0 - 1.0 and len(str(s.get("text", "x x x x")).split()) >= 4),
                 next((s for s in sents if s["t0"] >= want0 - 1.0), sents[0]))
    a = max(0.0, first["t0"] - 0.3)
    b = None
    lim = want1 + 1.0 if want1 > want0 + 2 else 1e9
    for s in sents:
        if s["t0"] < first["t0"]:
            continue
        if s["t1"] - a <= maxd and s["t1"] <= lim:
            b = s["t1"]
        elif b is None:
            b = min(s["t1"], a + maxd * 1.6)
            break
        else:
            break
    b = min(dur, (b or a + maxd) + 0.35)
    return a, b


def translate(ai, sents: list, src: str, dst: str) -> list:
    if not sents or not ai or not ai.ok:
        return sents
    j = ai.json(
        f"Traduis fidèlement ces sous-titres ({src or 'langue détectée'}) en langue « {dst} »"
        f"{' (arabe littéraire simple)' if dst == 'ar' else ''}, phrase par phrase, de façon naturelle et concise. "
        f"Réponds en JSON : {{\"lines\": [\"…\", …]}} (même nombre de lignes, même ordre).\n"
        + "\n".join(f"{i}. {s['text']}" for i, s in enumerate(sents)))
    lines = (j or {}).get("lines") if isinstance(j, dict) else None
    if not isinstance(lines, list) or len(lines) != len(sents):
        return sents
    return [dict(s, text=str(t).strip() or s["text"]) for s, t in zip(sents, lines)]


def sous_titres_incrustes(src) -> bool:
    """La vidéo porte déjà ses sous-titres dans l'image (sortie de Translate-video, marquée dans ses métadonnées) :
    le montage n'en ajoute pas une deuxième couche par-dessus."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=comment", "-of",
                            "default=nw=1:nk=1", str(src)], capture_output=True, text=True, timeout=60)
        return "sous-titres incrustés" in (r.stdout or "").lower()
    except Exception:  # noqa: BLE001
        return False


def prepare_insert(src: Path, a: float, b: float, orient: str, work: Path, name: str, lang: str, ai,
                   clip_sents: list | None = None, clip_lang: str | None = None) -> dict | None:
    """Normalise l'extrait [a, b] : image au format de sortie (sans déformation, fond flou), 30 i/s, son égalisé.
    Ajoute les sous-titres (traduits si l'extrait n'est pas dans la langue de la vidéo)."""
    W, H = SIZE[orient]
    d = q(b - a)
    if d < 2.0:
        return None
    vout, aout = work / f"{name}.mp4", work / f"{name}.wav"
    info = probe(src)
    if info["duration"] and b > info["duration"]:   # jamais au-delà de la fin de la vidéo jointe
        b = info["duration"]
        d = q(b - a)
        if d < 2.0:
            return None
    n = frames(d)
    from .media import HDR_TM, is_hdr
    tm = (HDR_TM + ",") if is_hdr(src) else ""   # vidéo jointe HDR (téléphone récent) : couleurs normales, pas délavées
    vf = (f"[0:v]{tm}fps={FPS},split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
          f"scale={W // 8}:{H // 8},boxblur=8:2,scale={W}:{H},eq=brightness=-0.15:saturation=0.6[bg];"
          f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease,setsar=1[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,"
          f"tpad=stop_mode=clone:stop_duration=2,trim=end_frame={n},setpts=N/{FPS}/TB,format=yuv420p[v]")
    try:
        run(["ffmpeg", "-y", "-ss", f"{a:.3f}", "-t", f"{d + 0.5:.3f}", "-i", src, "-filter_complex", vf, "-map", "[v]",
             "-frames:v", n, "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-an", vout], timeout=900)
        if info["audio"]:
            run(["ffmpeg", "-y", "-ss", f"{a:.3f}", "-t", f"{d:.3f}", "-i", src, "-vn", "-af",
                 "loudnorm=I=-16:TP=-1.5:LRA=11", "-ac", "2", "-ar", SAMPLE_RATE, "-c:a", "pcm_s16le", aout], timeout=600)
        else:
            run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo", "-t", f"{d:.3f}",
                 "-c:a", "pcm_s16le", aout])
    except Exception as e:  # noqa: BLE001
        log.warning("extrait %s inutilisable : %s", name, e)
        return None
    subs = []
    deja = sous_titres_incrustes(src)
    if deja:
        log.info("extrait %s : sous-titres déjà dans l'image (Translate-video) → pas de deuxième couche", name)
    if info["audio"] and not deja:
        if clip_sents is None:
            try:
                t = transcribe(aout, work, None, tag=f"{name}_asr")
                clip_lang = t.get("lang")
                clip_sents = sentences(t["words"])
                rel = [{"t0": s["t0"], "t1": s["t1"], "text": s["text"]} for s in clip_sents]
            except Exception as e:  # noqa: BLE001
                log.warning("sous-titres de l'extrait %s impossibles : %s", name, e)
                rel = []
        else:
            rel = [{"t0": s["t0"] - a, "t1": s["t1"] - a, "text": s["text"]} for s in clip_sents
                   if s["t1"] > a + 0.2 and s["t0"] < b - 0.2]
        rel = [dict(s, t0=max(0.0, s["t0"]), t1=min(d, s["t1"])) for s in rel if s["t1"] - s["t0"] > 0.3]
        translated = bool(clip_lang) and clip_lang[:2] != (lang or "")[:2]
        subs = translate(ai, rel, clip_lang or "", lang) if translated else rel
    return {"video": str(vout), "audio": str(aout), "duration": d, "frames": n, "subs": subs,
            "translated": bool(subs) and bool(clip_lang) and clip_lang[:2] != (lang or "")[:2], "clip_lang": clip_lang}


def is_youtube(c: dict) -> bool:
    return c.get("platform") == "youtube" or "youtu" in str(c.get("source_url") or "")


def quote_card_insert(c: dict, quote: str, orient: str, work: Path, name: str, lang: str, pw: int, ph: int) -> dict | None:
    """Extrait impossible à télécharger : la VRAIE déclaration montrée en carte plein écran pendant ton silence
    (vignette de la vidéo, citation fidèle, qui parle, média, date). Rien d'inventé : c'est la citation réelle."""
    try:
        img_p = thumbnail(c, work / "web" / f"{name}_thumb")
    except Exception:  # noqa: BLE001
        img_p = None
    when = str(c.get("uploaded") or c.get("date") or "")[:10]
    sub = " · ".join(x for x in (c.get("channel") or c.get("platform") or "", when) if x)
    return card_insert(quote, c.get("speaker") or "", sub, img_p, orient, work, name, pw, ph,
                       {"speaker": c.get("speaker") or "", "label": sub, "url": c.get("source_url"),
                        "title": c.get("title") or "", "source": c.get("channel") or c.get("platform") or ""}, lang)


def card_insert(text: str, label: str, sub: str, img_p, orient: str, work: Path, name: str, pw: int, ph: int,
                credit: dict, lang: str = "fr") -> dict | None:
    """Carte montrée pendant ton silence (photo facultative + texte + qui + où), comme un extrait : sert aux cartes
    citation et aux « écoutez ça » sans vidéo jointe."""
    from PIL import Image
    from .panels import open_image, render_panel
    quote = text
    try:
        W, H = SIZE[orient]
        panel = render_panel("statement", pw, ph, {"text": quote, "label": label, "sublabel": sub,
                                                   "image": open_image(img_p) if img_p else None},
                             work / "kwcards", name)
        frame = Image.open(panel["frame"]).convert("RGBA")
        card = Image.new("RGBA", frame.size, (0, 0, 0, 0))
        if panel.get("photo") and panel.get("hole"):
            x, y, w, h = panel["hole"]
            card.paste(Image.open(panel["photo"]).convert("RGBA").resize((w, h)), (x, y))
        card.alpha_composite(frame)
        k = min(W * 0.86 / card.width, H * 0.86 / card.height, 1.6)
        card = card.resize((int(card.width * k), int(card.height * k)), Image.LANCZOS)
        from . import config as C
        bg = Image.new("RGBA", (W, H), C.NAVY_DEEP + (255,))
        bg.alpha_composite(card, ((W - card.width) // 2, (H - card.height) // 2))
        png = work / f"{name}.png"
        bg.convert("RGB").save(png)
        d = q(max(5.0, min(12.0, len(quote.split()) / 2.6 + 1.5)))
        n = frames(d)
        vout, aout = work / f"{name}.mp4", work / f"{name}.wav"
        run(["ffmpeg", "-y", "-loop", "1", "-framerate", FPS, "-i", png, "-frames:v", n, "-vf", "format=yuv420p",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-an", vout], timeout=300)
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo", "-t", f"{d:.3f}",
             "-c:a", "pcm_s16le", aout])
        return {"video": str(vout), "audio": str(aout), "duration": d, "frames": n, "subs": [], "translated": False,
                "clip_lang": lang, "card": True, "credit": credit}
    except Exception as e:  # noqa: BLE001
        log.warning("carte %s impossible : %s", name, e)
        return None


def press_clip(res: dict, orient: str, work: Path, idx: int, lang: str, ai, maxd: float, used: set) -> dict | None:
    """Meilleur extrait téléchargeable d'une recherche presse (essaie jusqu'à 4 candidats)."""
    order = {"ia-affiné": 0, "sous-titres": 0, "ia": 1, "social": 1}
    cands = [c for c in res.get("clips", []) if c.get("source_url") and c.get("verdict") != "denial"]
    # à précision égale : d'abord les sources qui se téléchargent bien depuis GitHub (médias, Dailymotion…), YouTube
    # ensuite (il bloque souvent) — la pertinence reste le 1er critère
    cands.sort(key=lambda c: (order.get(c.get("timing"), 2), is_youtube(c), -float(c.get("score") or 0)))
    return clip_insert(cands[:4], orient, work, f"press{idx}", lang, ai, maxd, used)


def clip_insert(cands: list, orient: str, work: Path, idx, lang: str, ai, maxd: float, used: set) -> dict | None:
    """Télécharge et prépare le premier extrait possible parmi les candidats (déclarations horodatées)."""
    # ZÉRO RISQUE : sans IA de vérification, aucun extrait vidéo du web (seule la vidéo que TU as jointe/choisie, l'ouverture)
    if zero_risque() and not str(idx).startswith("opener"):
        log.info("  extrait vidéo %s écarté : IA de vérification indisponible (zéro risque → cartes)", idx)
        return None
    for k, c in enumerate(cands):
        if (c.get("source_url"), round(c.get("start", 0))) in used:
            continue
        a0, b0 = float(c.get("in", c.get("start", 0))), float(c.get("out", c.get("end", 0)))
        if b0 - a0 < 3:
            continue
        b0 = min(b0, a0 + maxd * 2.2)  # on télécharge un peu plus, la coupe se fait en fin de phrase
        f = download_section(c["source_url"], max(0.0, a0 - 1.0), b0 + 1.5, work / f"{idx}_{k}_raw")
        if not f:
            continue
        try:
            t = transcribe(f, work, None, tag=f"{idx}_{k}_asr")
        except Exception:  # noqa: BLE001
            t = {"words": [], "lang": ""}
        ss = sentences(t["words"])
        dur = probe(f)["duration"]
        quote_start = (float(c.get("start", a0)) - max(0.0, a0 - 1.0))
        a, b = choose_bounds(ss, quote_start, dur, maxd, dur)
        ins = prepare_insert(f, a, b, orient, work, f"insert_{idx}_{k}", lang, ai, ss, t.get("lang"))
        if ins:
            used.add((c.get("source_url"), round(c.get("start", 0))))
            ins["credit"] = {"speaker": c.get("speaker") or "", "role": c.get("speaker_role") or "",
                             "source": c.get("channel") or c.get("platform") or "", "date": c.get("uploaded") or "",
                             "url": c.get("source_url"), "title": c.get("title") or "", "quote": c.get("quote") or ""}
            return ins
    return None
