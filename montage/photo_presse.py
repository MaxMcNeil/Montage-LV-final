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


def photo_presse(query: str, lang: str, dest: Path, personne: bool | None = None) -> dict | None:
    """La photo de presse la plus proche de « query ». personne=True : d'abord les photos de la (des) personne(s) ;
    sinon d'abord l'image principale des articles qui parlent du sujet."""
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        return None
    dest = Path(dest).with_suffix(".jpg")
    if personne is None:   # « Prénom Nom » (ou deux noms) → personne
        personne = bool(re.fullmatch(r"(?:[A-ZÀ-Ý][\w'’-]+\s+){1,3}[A-ZÀ-Ý][\w'’-]+(?:\s+(?:et|and|e|و)\s+.+)?", q))

    def par_images():
        for c in _bing_images(q, lang):
            if _telecharge(c["img"], dest, lang):
                return {"path": str(dest), "title": c["title"] or q, "credit": _host(c["page"]) or _host(c["img"]),
                        "url": c["page"]}
        return None

    def par_articles():
        for a in _bing_news(q, lang):
            for u in (_og(a["page"], lang), a.get("thumb") or ""):
                if _telecharge(u, dest, lang):
                    return {"path": str(dest), "title": a["title"] or q, "credit": _host(a["page"]), "url": a["page"]}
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
