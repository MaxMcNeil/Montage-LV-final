"""CONTRÔLE UNIQUE de toute carte presse / Telegram avant dessin (29/12/2026). Constaté : titres en espagnol et en turc dans
une vidéo française, et un message Telegram de 2020 sur la Syrie dans un sujet Mali. Chaque carte doit être :
  1) DANS LA LANGUE de la vidéo (traduite par l'IA ; sans IA : gardée seulement si elle est sûrement dans la langue) ;
  2) SUR LE SUJET de ce que tu dis (jugé par l'IA) ;
  3) RÉCENTE (18 mois au plus, sauf si tu cites son année à voix haute).
Sinon elle n'apparaît pas."""
from __future__ import annotations

import datetime as dt
import logging
import re

from .filtre_presse import langue

log = logging.getLogger("montage.presse_carte")
MAX_JOURS = 548
NOMS = {"fr": "français", "ar": "arabe", "it": "italien", "en": "anglais", "es": "espagnol", "de": "allemand"}
_ETAT = {"ai": None, "lang": "", "dit": "", "vus": {}}


class CarteRefusee(Exception):
    pass


def preparer(ai, lang: str, dit: str) -> None:
    _ETAT.update(ai=ai, lang=(lang or "")[:2], dit=dit or "", vus={})


def trop_vieux(date: str, dit: str, aujourdhui: dt.date | None = None) -> bool:
    m = re.match(r"\s*(\d{2})/(\d{2})/(\d{4})", str(date or "")) or None
    if not m:
        return False
    try:
        d = dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return False
    return ((aujourdhui or dt.date.today()) - d).days > MAX_JOURS and str(d.year) not in dit


def _juger(titre: str) -> str | None:
    """Titre dans la langue de la vidéo, ou None (hors sujet / impossible à traduire)."""
    ai, lang, dit = _ETAT["ai"], _ETAT["lang"], _ETAT["dit"]
    if ai is not None and getattr(ai, "ok", False):
        try:
            j = ai.json(f"""Une carte presse va s'afficher à l'écran d'une vidéo en {NOMS.get(lang, lang)}.
CE QUE DIT L'AUTEUR : {dit[:6000]}
TITRE DE LA CARTE : {titre[:400]}
1. "sur_sujet" : true SEULEMENT si ce titre parle d'un fait, d'un pays ou d'une personne dont l'auteur parle vraiment.
2. "titre" : ce titre en {NOMS.get(lang, lang)}, fidèle, sans rien ajouter, sans hashtags (recopié s'il l'est déjà).
Réponds en JSON : {{"sur_sujet": true, "titre": "..."}}""")
        except Exception as e:  # noqa: BLE001
            log.warning("contrôle de carte indisponible (%s)", str(e)[:80])
            j = None
        if isinstance(j, dict) and "sur_sujet" in j:
            t = " ".join(str(j.get("titre") or "").split())
            if j.get("sur_sujet") is not True or not t or langue(t) not in ("", lang):
                return None
            return t
    return titre if langue(titre) == lang else None


def controle(data: dict) -> dict:
    """Modifie data["headline"] sur place ; lève CarteRefusee si la carte ne doit pas apparaître."""
    titre = " ".join(str(data.get("headline") or "").split())
    if not _ETAT["lang"] or not titre:
        return data
    if trop_vieux(data.get("date", ""), _ETAT["dit"]):
        raise CarteRefusee(f"article trop ancien ({data.get('date')}) : {titre[:70]}")
    if titre not in _ETAT["vus"]:
        _ETAT["vus"][titre] = _juger(titre)
    if not _ETAT["vus"][titre]:
        raise CarteRefusee(f"hors sujet ou pas en « {_ETAT['lang']} » : {titre[:70]}")
    data["headline"] = _ETAT["vus"][titre]
    return data
