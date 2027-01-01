"""Titres affichés en bas de l'écran (et chapitres YouTube) : chacun dit CE QUE TU DIS à cet instant (01/01/2027 : « PROJET DE LOI ET
LIBERTÉS », un titre de sommaire, sans rapport avec ce qu'on entendait). Chaque titre est relu avec les phrases prononcées pendant qu'il
est à l'écran ; ce qui n'est pas prouvé par ta voix n'est pas affiché."""
from __future__ import annotations

import logging
import re

from .util import norm

log = logging.getLogger("montage.titres")

# mots de sommaire : ils ne disent rien à quelqu'un qui arrive
CREUX = re.compile(r"\b(?:introduction|intro|conclusion|contexte|citations?|pr[ée]sentation|pr[ée]c[ée]dents?|historiques?|questions?|enjeux?|analyse|r[ée]actions?|"
                   r"t[ée]moignages?|d[ée]bat|bilan|perspectives?|aspects?|suite|partie|th[èe]mes?|point sur|overview|background|context|summary|introduzione|contesto|"
                   r"conclusione|resumen|contexto|einleitung|fazit)\b|^(?:مقدمة|خاتمة|السياق|تحليل|خلاصة|أسئلة)", re.I)
PROMPT = """Langue : {lang}. Des titres s'affichent en bas d'une vidéo d'actualité, comme sur une chaîne d'info. Sujet de la vidéo : {sujet}
Pour chacun, voici ce que l'auteur DIT pendant que le titre est à l'écran, puis ce qui suit. Écris LE titre juste pour ce moment :
- il dit le FAIT précis qu'on entend à cet instant (qui fait quoi, combien, à qui), comme un titre de journal : 3 à 8 mots, 48 caractères au plus ;
- quelqu'un qui arrive à cette seconde comprend de quoi on parle ; il colle à « à l'écran » avant tout, pas à la suite ;
- INTERDIT : les titres de sommaire (« Précédents historiques », « Questions financières », « Projet de loi et libertés », « Témoignage au Sénat »,
  « Introduction »), les mots vagues, « X et Y » sans verbe, un fait ou un chiffre absent du passage ;
- une accusation se dit en question ou avec sa source (« Selon l'avocat, … »), jamais comme un fait établi.
"preuve" : 3 à 10 mots COPIÉS du passage « à l'écran », qui montrent que le titre dit vrai. Si l'ancien titre est déjà bon, garde-le.
Réponds en JSON : {{"titres": [{{"n": numéro, "titre": "…", "preuve": "…"}}]}}

{passages}"""


def _racines(t: str) -> set:
    return {w[:5] for w in norm(t).split() if len(w) >= 4}


def _tient(titre: str, passage: str, sujet: str) -> bool:
    """Sans IA : un titre n'est gardé que s'il reprend les mots du passage et ne ressemble pas à un sommaire."""
    r = _racines(titre)
    return bool(r) and not CREUX.search(titre) and len(r & _racines(passage)) >= max(1, len(r) // 2)


def corriger(ai, lang: str, sents: list, chapitres: list, sujet: str) -> list:
    """Met le bon titre à chaque chapitre (modifie la liste). « cache » = vrai : rien de sûr, pas de bandeau. Renvoie les notes."""
    notes, lots = [], []
    for k, c in enumerate(chapitres):
        if c["s"] >= len(sents):
            continue
        fin = chapitres[k + 1]["s"] if k + 1 < len(chapitres) else len(sents)
        t0 = sents[c["s"]]["t0"]
        ecran = " ".join(s["text"] for s in sents[c["s"]:fin] if s["t0"] < t0 + 9)
        suite = " ".join(s["text"] for s in sents[c["s"]:fin] if s["t0"] >= t0 + 9)[:420]
        lots.append((k, c, ecran[:600], suite))
    if not lots:
        return notes
    rep = {}
    try:
        j = ai.json(PROMPT.format(lang=lang, sujet=sujet or "(voir les passages)", passages="\n\n".join(
            f"[{k}] ancien titre : « {c['title']} »\nà l'écran : {e}\nensuite : {s or '(fin)'}" for k, c, e, s in lots)))
        for x in (j or {}).get("titres") or [] if isinstance(j, dict) else []:
            try:
                rep[int(x["n"])] = (" ".join(str(x.get("titre") or "").split()).strip(" .«»\""), str(x.get("preuve") or ""))
            except (KeyError, TypeError, ValueError):
                continue
    except Exception as e:  # noqa: BLE001 - jamais bloquant
        log.warning("titres : relecture IA impossible (%s)", str(e)[:80])
    for k, c, e, s in lots:
        t, p = rep.get(k, ("", ""))
        pas = e + " " + s
        nombres = set(re.findall(r"\d+", t))
        bon = (bool(t) and 2 <= len(t.split()) <= 10 and len(t) <= 58 and not CREUX.fullmatch(t) and not (CREUX.search(t) and len(t.split()) <= 3)
               and len(norm(p).split()) >= 2 and norm(p) in norm(pas) and nombres <= set(re.findall(r"\d+", pas + " " + sujet)))
        if bon:
            if norm(t) != norm(c["title"]):
                notes.append(f"« {c['title']} » → « {t} »")
            c["title"] = t
        elif not _tient(c["title"], e, sujet):
            c["cache"] = True
            notes.append(f"« {c['title']} » : pas affiché (rien dans ta voix à cet instant ne le justifie)")
    if notes:
        log.info("Titres relus avec ta voix : %s", " ; ".join(notes))
    return notes
