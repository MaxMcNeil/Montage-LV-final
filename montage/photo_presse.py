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


def nom_seul(q: str, label: str = "") -> str:
    """Le NOM de la personne, sans le contexte de la recherche : « Anthony Fauci Senate hearing testimony mask » → « Anthony Fauci ».
    31/12/2026 : le dernier mot (« mask ») était pris pour le nom de famille → aucune photo n'était jamais trouvée."""
    def nu(t):
        t = re.sub(r"(?i)^(?:(?:dr|prof|pr|me|m|mr|mrs|ms|mme|sen|sénateur|senator|président|president|gouverneur|governor|docteur|doctor|maître)\.?\s+)+", "",
                   re.sub(r"\([^)]*\)", " ", str(t or "")).split(",")[0].strip())
        return re.sub(r"\s+", " ", t).strip()
    lb, q0 = nu(label), nu(q)
    if 2 <= len(lb.split()) <= 5 and _sans_accent(lb.split()[-1]).lower() in _sans_accent(q0).lower() and lb[:1].upper() == lb[:1] \
            and not re.search(r"\s(?:et|and|e|و)\s", q0):
        return lb
    fin = re.sub(r"(?:\s+[a-zà-ÿ0-9]\S*)+$", "", q0) or q0        # mots de contexte en minuscules à la fin
    if re.search(r"\s(?:et|and|e|و)\s", q0):
        return fin
    m = re.match(r"(?:[A-ZÀ-Ý][\w'’.-]*\s+){1,3}?[A-ZÀ-Ý][\w'’-]+(?=\s+[a-zà-ÿ0-9]|\s*$)", q0)
    return m.group(0) if m else fin


def _hors_sujet(c: dict) -> bool:
    txt = f"{c.get('img', '')} {c.get('page', '')}".lower()
    return any(x in txt for x in HORS_SUJET) or bool(MOTS_HORS.search(c.get("title") or ""))


def _nomme(c: dict, noms: list[str]) -> bool:
    """La photo vient-elle d'une page qui NOMME bien la (les) personne(s) ? (titre, adresse de la page ou de l'image)
    « Thomas Braden » ne doit jamais donner Thomas le petit train, ni « Harry S. Truman » Harry Styles."""
    txt = _sans_accent(f"{c.get('title', '')} {c.get('page', '')} {c.get('img', '')}").replace("-", " ").replace("_", " ")
    return all(re.search(rf"\b{re.escape(n)}\b", txt) for n in noms)


def _memes_noms(attendu: str, vu: str) -> bool:
    """« attendu » et « vu » désignent-ils la même personne ? Tous les mots du nom le plus court doivent se retrouver
    (orthographe proche tolérée : el-Sisi / al-Sissi) dans le plus long. Aucun mot en commun → personne différente."""
    from difflib import SequenceMatcher

    def mots(x):
        x = re.sub(r"\b(?:el|al)[-\s]", "", _n(x))
        return [w[2:] if w.startswith("ال") and len(w) > 4 else w for w in x.replace("-", " ").split() if len(w) > 1]
    a, b = mots(attendu), mots(vu)
    if not a or not b:
        return False
    court, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return all(any(SequenceMatcher(None, t, u).ratio() >= 0.8 for u in long_) for t in court)


def _sans_visage(path: Path, q: str = "", titre: str = "") -> bool | None:
    """Photo d'un LIEU / FAIT / OBJET : refusée si elle montre un AUTRE sujet ou un autre pays (30/12/2026 : des
    responsables indiens sur une vidéo d'Oman), ou si un visage de personne y domine (on ne sait pas qui c'est — jamais
    le visage d'un inconnu ou d'une personnalité au hasard à côté d'une affaire). None = IA indisponible."""
    if VERIF is None or not getattr(VERIF, "ok", False):
        return None
    try:
        j = VERIF.json("Regarde cette image. Un ou plusieurs VISAGES de personnes y sont-ils bien visibles et "
                       "reconnaissables (portrait, personne au premier plan, foule de près) ? Une silhouette lointaine, "
                       "de dos ou floue ne compte pas.\n"
                       f"Cette image doit illustrer : « {q} ». Elle vient d'une page intitulée « {titre or 'inconnu'} ». "
                       f"La vidéo dit : « {SUJET[:500]} ».\nLis les textes, logos et drapeaux visibles. \"meme_sujet\" : "
                       "l'image montre-t-elle bien ce sujet, dans le bon pays ? false si le texte, le logo, le drapeau ou le "
                       "titre de la page parle d'un autre pays, d'autres responsables ou d'une autre affaire, ou au moindre "
                       "doute.\nRéponds en JSON : {\"visage\": true|false, \"lu\": \"\", \"meme_sujet\": true|false}",
                       image=("image/jpeg", Path(path).read_bytes()), media_key="sujet|" + __import__("hashlib").md5(Path(path).read_bytes() + f"{q}|{titre}".encode()).hexdigest())
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(j, dict) or "visage" not in j:
        return None
    if j.get("visage"):
        log.info("  photo refusée : un visage non vérifié y domine")
    if j.get("meme_sujet") is False:
        log.info("  photo refusée : autre sujet ou autre pays que « %s » (lu : %s)", q, str(j.get("lu") or "")[:80])
    return not j.get("visage") and j.get("meme_sujet") is not False


def visage_net(path: Path) -> bool:
    """Un vrai visage, assez grand, se voit sur la photo (jamais une personne de dos, coupée au cou ou perdue au loin)."""
    try:
        import cv2
        from .cadrage import _detecteur
        im = cv2.imread(str(path))
        f = _detecteur()(im)
        return bool(len(f)) and max(float(x[2]) for x in f) / im.shape[1] >= 0.045
    except Exception as e:  # noqa: BLE001 - mesure impossible : l'IA reste seule juge
        log.info("  visage non mesuré (%s)", str(e)[:60])
        return True


def _meme_personne(qui: str, role: str, vu: str, fiche: str, page: str = "") -> bool:
    """HOMONYMES (31/12/2026 : « Alex Jones », l'animateur américain, illustré par Alex Jones, la présentatrice de la BBC). Le nom ne
    suffit pas : la personne de la photo doit être CELLE dont tu parles (métier, pays, sexe, époque, affaire). Doute = refus."""
    dernier = _n(_sans_accent(qui)).split()[-1:] or [""]
    passages = " ".join(t for t in TEXTE if dernier[0] and dernier[0] in _n(_sans_accent(t)))[:900]
    try:
        j = VERIF.json(f"Une vidéo d'actualité parle de « {qui} »" + (f", présenté comme : {role}" if role else "") + f". Ce qu'elle en dit : « {passages or SUJET[:500]} ».\n"
                       f"Une photo montre : « {vu} » — {fiche or 'sans autre précision'}" + (f" ; page d'où vient la photo : « {page[:160]} »" if page else "") + ".\n"
                       "Plusieurs personnes connues portent souvent le même nom. Est-ce LA MÊME personne ? Compare le métier, le pays, le sexe (accords "
                       "masculin / féminin du texte), l'époque et l'affaire. Une seule contradiction, ou un doute : false.\n"
                       "Réponds en JSON : {\"de_qui_parle_la_video\": \"…\", \"qui_est_sur_la_photo\": \"…\", \"homonymes_connus\": [], "
                       "\"meme_personne\": true|false, \"certitude\": 0-100}")
        ok = isinstance(j, dict) and j.get("meme_personne") is True and float(j.get("certitude") or 0) >= 80
        if not ok:
            log.info("  photo refusée pour « %s » : HOMONYME ou doute (la vidéo parle de « %s », la photo montre « %s »)", qui,
                     str((j or {}).get("de_qui_parle_la_video") or "?")[:90], str((j or {}).get("qui_est_sur_la_photo") or vu)[:90])
        return ok
    except Exception:  # noqa: BLE001
        return False


def _vue_par_ia(path: Path, qui: str, role: str, page: str = "") -> bool | None:
    """IDENTIFICATION À L'AVEUGLE : l'IA dit QUI est sur la photo SANS qu'on lui souffle le nom attendu (sinon elle
    confirme n'importe quoi). La photo n'est gardée que si le nom qu'elle donne est celui de la personne citée, avec
    certitude. Personne inconnue du grand public, autre personne, doute, IA indisponible → photo refusée (jamais le
    visage d'un innocent sur une affaire d'escroquerie). None = IA indisponible (traité comme un refus)."""
    if VERIF is None or not getattr(VERIF, "ok", False):
        return None
    try:
        j = VERIF.json("Regarde cette image. Qui est la personne PRINCIPALE (au premier plan, la plus visible) ? "
                       "Identifie-la par son VISAGE uniquement : ignore tout texte, légende, nom ou logo écrit dans "
                       "l'image. Si tu ne reconnais pas ce visage avec certitude comme celui d'une personnalité publique "
                       "précise, mets un nom vide — ne devine JAMAIS. Dis aussi si c'est une vraie photographie (pas un "
                       "dessin, un jouet, un mème, un montage). Réponds en JSON : {\"nom_latin\": \"…\", \"nom_arabe\": "
                       "\"…\", \"fiche\": \"sexe, métier, pays de cette personne\", \"certitude\": 0-100, \"photo_reelle\": true|false, \"autre_personnalite_dominante\": "
                       "true|false}",
                       image=("image/jpeg", Path(path).read_bytes()), media_key="photo-id2|" + __import__("hashlib").md5(Path(path).read_bytes()).hexdigest())
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(j, dict):
        return None
    vu = " / ".join(x for x in (str(j.get("nom_latin") or "").strip(), str(j.get("nom_arabe") or "").strip()) if x)
    try:
        cert = float(j.get("certitude") or 0)
    except (TypeError, ValueError):
        cert = 0.0
    ok = (bool(vu) and cert >= 70 and j.get("photo_reelle") is not False and not j.get("autre_personnalite_dominante")
          and any(_memes_noms(qui, x) for x in (j.get("nom_latin") or "", j.get("nom_arabe") or "") if x))
    if ok and not _meme_personne(qui, role, vu, str(j.get("fiche") or "")[:160], page):
        return False
    log.info("  photo %s pour « %s » : l'IA y voit « %s » (certitude %s)", "GARDÉE" if ok else "refusée", qui,
             vu or "personne de connu", int(cert))
    return ok


TEXTE: list = []          # toutes tes phrases (branchées par __main__) : elles disent de QUI tu parles, en cas d'homonyme
SUJET = ""                # début de ce que tu dis (branché par __main__) : l'IA vérifie que la photo parle bien de CE sujet
PERSONNES: set = set()   # noms de personnes connus par le plan du montage (normalisés) — branché par __main__
_EST_P: dict = {}


def _n(s: str) -> str:
    from .util import norm
    return norm(s)


def est_personne(q: str) -> bool:
    """« q » est-il le nom d'une PERSONNE ? Latin : « Prénom Nom » en majuscules. Arabe (pas de majuscules) et autres
    écritures : un nom déjà connu comme personne par le plan, sinon l'IA (une petite question, mémorisée)."""
    q2 = re.sub(r"\b(?:el|al)-(?=[A-Z])", "", q)    # particules des noms : « el-Sisi », « bin Salman », « de Gaulle »
    q2 = re.sub(r"\b(?:bin|ben|ibn|bint|abu|von|van|del|da|di)\s+(?=[A-ZÀ-Ý])", "", q2)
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

    if VERIF is None or not getattr(VERIF, "ok", False):
        log.info("  photo presse « %s » : IA de vérification indisponible → aucune photo (cartes à la place)", q)
        return None
    noms = _noms(q) if personne else []
    vus = {"ia": 0}

    def bonne(c: dict) -> bool:
        """Candidate acceptable AVANT téléchargement : jamais jeunesse / fond d'écran / fan-art ; pour une personne, la page
        doit la nommer (nom de famille)."""
        return not _hors_sujet(c) and (not noms or _nomme(c, noms))

    def validee(titre: str = "") -> bool:
        """APRÈS téléchargement, pour une personne : l'IA confirme que c'est bien elle (3 regards au plus par personne)."""
        if vus["ia"] >= 4:     # 4 photos refusées : on arrête, pas de photo (jamais « au hasard » après les refus)
            return False
        vus["ia"] += 1
        if not personne:       # lieu / fait / objet : jamais un visage non vérifié ; IA indisponible = pas de photo
            return _sans_visage(dest, q, titre) is True
        if not visage_net(dest):
            log.info("  photo refusée pour « %s » : aucun visage net", q)
            return False
        return _vue_par_ia(dest, q, role, titre) is True    # IA indisponible ou doute = REFUS (sécurité juridique)

    def par_images():
        recherche = f"{q} {role}".strip() if personne and role else q
        cands = _bing_images(recherche, lang) + (_bing_images(q, lang) if recherche != q else [])
        vus["images"] = len(cands)
        for c in cands:
            if vus["ia"] >= 4:
                break
            if bonne(c) and _telecharge(c["img"], dest, lang) and validee(c.get("title") or ""):
                return {"path": str(dest), "title": c["title"] or q, "credit": _host(c["page"]) or _host(c["img"]),
                        "url": c["page"], "personne": personne}
        return None

    def par_articles():
        arts = _bing_news(q, lang)
        vus["articles"] = len(arts)
        for a in arts:
            c = {"title": a.get("title") or "", "page": a.get("page") or "", "img": ""}
            if not bonne(c):
                continue
            if vus["ia"] >= 4:
                break
            for u in (_og(a["page"], lang), a.get("thumb") or ""):
                if _telecharge(u, dest, lang) and validee(a.get("title") or ""):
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
    log.info("  pas de photo de presse pour « %s » (%s image(s) et %s article(s) proposés par le moteur, %d regardé(s) par l'IA)", q,
             vus.get("images", "?"), vus.get("articles", "?"), vus["ia"])
    return None
