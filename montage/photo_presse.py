"""PHOTOS DE PRESSE (jamais Wikipédia / Wikimedia) : l'image la plus proche de ce que tu dis.

- une personne → sa photo dans la presse (deux personnes : « A et B » → une photo d'eux ensemble si elle existe) ;
- un fait, une décision, un événement → la photo d'ARTICLE de presse qui en parle (image principale de l'article) ;
- jamais : Wikipédia, Wikimedia, banques d'images à filigrane (Getty, Shutterstock, Alamy…), réseaux sociaux.
Moteur : Bing (actualités puis images), gratuit, sans clé. Aucune photo trouvée → pas de photo (jamais de photo hors sujet).
Retour compatible avec l'ancien wiki_image : {"path", "title", "credit"} (crédit = le site de presse)."""
from __future__ import annotations

import html
import io
import json
import logging
import re
import urllib.parse
from pathlib import Path

import requests

log = logging.getLogger("montage")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
EXCLUS = ("wikipedia.", "wikimedia.", "wikidata.", "wikiwand.", "shutterstock.", "alamy.", "gettyimages.", "istockphoto.",
          "dreamstime.", "depositphotos.", "123rf.", "stock.adobe.", "adobestock.", "pinterest.", "pinimg.", "facebook.",
          "fbcdn.", "instagram.", "lookaside.", "tiktok.", "x.com", "twimg.", "freepik.", "vectorstock.", "canstockphoto.",
          "bigstockphoto.", "pond5.", "storyblocks.", "fotolia.", "agefotostock.", "bing.com", "msn.com/_", "gstatic.")
# jamais pour illustrer une personne ou un fait d'actualité : dessins animés, jeunesse, fonds d'écran, fan-art, jouets
HORS_SUJET = ("pbskids.", "pbs.org/kids", "cbeebies", "bbc.co.uk/cbbc", "nickjr.", "nick.com", "disney", "cartoonnetwork.",
              "fandom.", "wallpaper", "deviantart.", "artstation.", "pixiv.", "redbubble.", "teepublic.", "zazzle.", "etsy.",
              "amazon.", "ebay.", "aliexpress.", "toys", "lego.", "mattel.", "thomasandfriends", "curiousgeorge",
              "imdb.", "themoviedb.", "rottentomatoes.", "spotify.", "genius.com", "last.fm", "billboard.")
MOTS_HORS = re.compile(r"\b(?:cartoon|dessin anim[ée]|animated|kids?|enfants?|wallpapers?|fond d'[ée]cran|toy|jouet|"
                       r"fan ?art|clipart|illustration|vector|mascot|mascotte|coloriage|coloring|meme|lyrics|paroles|"
                       r"album|concert|tour|fashion|mode)\b", re.I)
VERIF = None          # IA du montage (vision) : branchée par __main__ ; sans elle, contrôle par le nom seulement
MARCHES = {"fr": ("fr-FR", "FR"), "ar": ("ar-SA", "SA"), "it": ("it-IT", "IT"), "en": ("en-US", "US")}
_DEJA: set = set()          # une même photo n'apparaît jamais deux fois dans la vidéo


def _host(u: str) -> str:
    try:
        return (urllib.parse.urlparse(u).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _exclu(u: str) -> bool:
    lu = (u or "").lower()
    return (not lu.startswith("http")) or any(x in lu for x in EXCLUS)


def _get(url: str, params=None, timeout=20, lang="fr"):
    try:
        r = requests.get(url, params=params, timeout=timeout,
                         headers={"User-Agent": UA, "Accept-Language": f"{MARCHES.get(lang, MARCHES['fr'])[0]},fr;q=0.8,en;q=0.6"})
        return r if r.status_code == 200 else None
    except requests.RequestException:
        return None


def _bing_images(q: str, lang: str, n: int = 14) -> list[dict]:
    mk, cc = MARCHES.get(lang, MARCHES["fr"])
    r = _get("https://www.bing.com/images/search", {"q": q, "form": "HDRSC2", "first": "1", "setlang": mk, "cc": cc,
                                                    "qft": "+filterui:imagesize-large+filterui:photo-photo"}, lang=lang)
    out = []
    for m in re.finditer(r'\sm="(\{[^"]+\})"', r.text if r else ""):
        try:
            j = json.loads(html.unescape(m.group(1)))
        except ValueError:
            continue
        u, page = j.get("murl") or "", j.get("purl") or ""
        if u and not _exclu(u) and not _exclu(page):
            out.append({"img": u, "page": page, "title": html.unescape(j.get("t") or "")})
        if len(out) >= n:
            break
    return out


def _bing_news(q: str, lang: str, n: int = 8) -> list[dict]:
    mk, cc = MARCHES.get(lang, MARCHES["fr"])
    r = _get("https://www.bing.com/news/search", {"q": q, "format": "rss", "setlang": mk, "cc": cc}, lang=lang)
    out = []
    for it in re.findall(r"<item>(.*?)</item>", r.text if r else "", re.S):
        lk = re.search(r"<link>(.*?)</link>", it, re.S)
        ti = re.search(r"<title>(.*?)</title>", it, re.S)
        im = re.search(r"<News:Image>(.*?)</News:Image>", it, re.S)
        url = html.unescape(lk.group(1).strip()) if lk else ""
        if "bing.com" in url and "url=" in url:            # lien de redirection Bing → vrai article
            url = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("url", [url])[0]
        if url and not _exclu(url):
            out.append({"page": url, "title": re.sub(r"<[^>]+>", "", html.unescape(ti.group(1))).strip() if ti else "",
                        "thumb": html.unescape(im.group(1).strip()) if im else ""})
        if len(out) >= n:
            break
    return out


def _og(page: str, lang: str) -> str:
    r = _get(page, timeout=15, lang=lang)
    if not r:
        return ""
    t = r.text[:400_000]
    m = re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)(?::src)?["\'][^>]+content=["\']([^"\']+)', t, re.I) \
        or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)', t, re.I)
    if not m:
        return ""
    u = html.unescape(m.group(1))
    return ("https:" + u) if u.startswith("//") else urllib.parse.urljoin(page, u)


def _telecharge(u: str, dest: Path, lang: str) -> bool:
    if not u or _exclu(u) or u in _DEJA:
        return False
    r = _get(u, timeout=25, lang=lang)
    if not r or len(r.content) < 15_000 or "image" not in (r.headers.get("content-type") or "image"):
        return False
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(r.content))
        w, h = im.size
        if w < 560 or h < 315 or not (0.5 <= w / h <= 2.4):      # trop petite, logo, bannière : refusée
            return False
        im = im.convert("RGB")
        dest.parent.mkdir(parents=True, exist_ok=True)
        im.save(dest, "JPEG", quality=92)
    except Exception:  # noqa: BLE001 - image illisible : on passe à la suivante
        return False
    _DEJA.add(u)
    return True


def _sans_accent(s: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", (s or "").lower()) if not unicodedata.combining(c))


def _noms(q: str) -> list[str]:
    """Noms de famille à retrouver : « Harry S. Truman » → [truman] ; « Macron et Merz » → [macron, merz]."""
    out = []
    for part in re.split(r"\s+(?:et|and|e|و)\s+", q):
        w = [x for x in re.findall(r"[\w'’-]+", _sans_accent(part)) if len(x) > 2]
        if w:
            out.append(w[-1])
    return out


def _hors_sujet(c: dict) -> bool:
    txt = f"{c.get('img', '')} {c.get('page', '')}".lower()
    return any(x in txt for x in HORS_SUJET) or bool(MOTS_HORS.search(c.get("title") or ""))


def _nomme(c: dict, noms: list[str]) -> bool:
    """La photo vient-elle d'une page qui NOMME bien la (les) personne(s) ? (titre, adresse de la page ou de l'image)
    « Thomas Braden » ne doit jamais donner Thomas le petit train, ni « Harry S. Truman » Harry Styles."""
    txt = _sans_accent(f"{c.get('title', '')} {c.get('page', '')} {c.get('img', '')}").replace("-", " ").replace("_", " ")
    return all(re.search(rf"\b{re.escape(n)}\b", txt) for n in noms)


def _vue_par_ia(path: Path, qui: str, role: str) -> bool | None:
    """L'IA regarde la photo : est-ce une VRAIE photo de cette personne ? None = IA indisponible (on garde le contrôle
    par le nom)."""
    if VERIF is None or not getattr(VERIF, "ok", False):
        return None
    try:
        j = VERIF.json(f"Regarde cette image. Est-ce une PHOTOGRAPHIE RÉELLE de {qui}{f' ({role})' if role else ''} — "
                       f"la vraie personne, pas un homonyme, pas une célébrité qui porte le même prénom, pas un dessin "
                       f"animé, un jouet, une illustration ou un mème ? Elle doit être LE SUJET PRINCIPAL de la photo "
                       f"(au premier plan, la plus visible) : si une AUTRE personnalité domine l'image (ex. un religieux, "
                       f"un autre dirigeant au centre), réponds non. Pour une personnalité historique, une photo "
                       f"d'archive en noir et blanc convient. Réponds en JSON : {{\"ok\": true}} ou {{\"ok\": false, "
                       f"\"vu\": \"ce que montre l'image en 5 mots\"}}",
                       image=("image/jpeg", Path(path).read_bytes()), media_key=f"photo-ok|{qui}|{Path(path).stat().st_size}")
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(j, dict) or "ok" not in j:
        return None
    if not j.get("ok"):
        log.info("  photo refusée pour « %s » : %s", qui, str(j.get("vu") or "pas la bonne personne")[:60])
    return bool(j.get("ok"))


PERSONNES: set = set()   # noms de personnes connus par le plan du montage (normalisés) — branché par __main__
_EST_P: dict = {}


def _n(s: str) -> str:
    from .util import norm
    return norm(s)


def est_personne(q: str) -> bool:
    """« q » est-il le nom d'une PERSONNE ? Latin : « Prénom Nom » en majuscules. Arabe (pas de majuscules) et autres
    écritures : un nom déjà connu comme personne par le plan, sinon l'IA (une petite question, mémorisée)."""
    q2 = re.sub(r"\b(?:el|al)-(?=[A-Z])", "", q)    # particules des noms : « el-Sisi », « bin Salman », « de Gaulle »
    q2 = re.sub(r"\b(?:bin|ben|ibn|bint|abu|von|van|del|da|di|de(?!\s+la\b))\s+(?=[A-ZÀ-Ý])", "", q2)
    if re.fullmatch(r"(?:[A-ZÀ-Ý][\w'’.-]*\s+){1,3}[A-ZÀ-Ý][\w'’-]+(?:\s+(?:et|and|e|و)\s+.+)?", q2):
        return True
    if re.search(r"[A-Za-zÀ-ÿ]", q) or not (2 <= len(q.split()) <= 5):
        return False
    k = _n(q)
    if k in PERSONNES or any(k and (k in x or x in k) and len(x.split()) >= 2 for x in PERSONNES):
        return True
    if k in _EST_P:
        return _EST_P[k]
    r = False
    if VERIF is not None and getattr(VERIF, "ok", False):
        try:
            j = VERIF.json(f"« {q} » est-il le nom d'une PERSONNE réelle (personnalité, dirigeant, individu) — et pas une "
                           f"institution, un lieu, un objet ou un concept ? Réponds en JSON : {{\"personne\": true|false}}")
            r = bool(isinstance(j, dict) and j.get("personne"))
        except Exception:  # noqa: BLE001
            r = False
    _EST_P[k] = r
    return r


def photo_presse(query: str, lang: str, dest: Path, personne: bool | None = None, role: str = "") -> dict | None:
    """La photo de presse la plus proche de « query ». personne=True : d'abord les photos de la (des) personne(s) ;
    sinon d'abord l'image principale des articles qui parlent du sujet."""
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        return None
    dest = Path(dest).with_suffix(".jpg")
    if personne is None:   # « Prénom Nom » (ou deux noms) → personne ; arabe / autre écriture sans majuscules : voir est_personne
        personne = est_personne(q)

    noms = _noms(q) if personne else []
    vus = {"ia": 0}

    def bonne(c: dict) -> bool:
        """Candidate acceptable AVANT téléchargement : jamais jeunesse / fond d'écran / fan-art ; pour une personne, la page
        doit la nommer (nom de famille)."""
        return not _hors_sujet(c) and (not noms or _nomme(c, noms))

    def validee() -> bool:
        """APRÈS téléchargement, pour une personne : l'IA confirme que c'est bien elle (3 regards au plus par personne)."""
        if not personne or vus["ia"] >= 3:
            return True
        vus["ia"] += 1
        ok = _vue_par_ia(dest, q, role)
        return ok is not False

    def par_images():
        recherche = f"{q} {role}".strip() if personne and role else q
        for c in _bing_images(recherche, lang) + (_bing_images(q, lang) if recherche != q else []):
            if bonne(c) and _telecharge(c["img"], dest, lang) and validee():
                return {"path": str(dest), "title": c["title"] or q, "credit": _host(c["page"]) or _host(c["img"]),
                        "url": c["page"], "personne": personne}
        return None

    def par_articles():
        for a in _bing_news(q, lang):
            c = {"title": a.get("title") or "", "page": a.get("page") or "", "img": ""}
            if not bonne(c):
                continue
            for u in (_og(a["page"], lang), a.get("thumb") or ""):
                if _telecharge(u, dest, lang) and validee():
                    return {"path": str(dest), "title": a["title"] or q, "credit": _host(a["page"]), "url": a["page"],
                            "personne": personne}
        return None

    for f in ((par_images, par_articles) if personne else (par_articles, par_images)):
        try:
            got = f()
        except Exception as e:  # noqa: BLE001 - recherche d'image : jamais bloquante
            log.info("  photo presse « %s » : %s", q, e)
            got = None
        if got:
            log.info("  photo presse « %s » → %s", q, got["credit"])
            return got
    log.info("  pas de photo de presse pour « %s »", q)
    return None
