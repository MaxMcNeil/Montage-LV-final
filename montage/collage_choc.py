"""💥 COLLAGE CHOC (01/01/2027) — toutes les vidéos longues, toutes les chaînes et langues (jamais les Shorts).

Ordre du début : 1) les extraits choc (ou le document commenté), 2) CE collage : 3 ou 4 bouts de phrases, les plus durs que TU prononces
dans la vidéo (5 à 10 s en tout), 3) la vidéo telle qu'avant.
Ta vraie voix, ton image à cet instant (noir et blanc, papier déchiré), tes mots posés un par un quand tu les dis. Sans visage (Faceless,
écran noir) : les images de la vidéo ou les pages du document à la place. Aucun son aigu, aucun effet clignotant.
Jamais bloquant : rien d'assez fort, ou un problème → la vidéo d'avant, sans collage (et c'est écrit).

Utilisé par Montage LV final (dans la ligne de temps) ; en ligne de commande pour Faceless et Build Video (vidéo déjà finie) :
  python -m montage.collage_choc video.mp4 --mots transcript.json --a 12.4 --langue ar"""
from __future__ import annotations

import logging
import math
import re
import subprocess
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from . import config as C
from . import panels as P
from .util import norm

log = logging.getLogger("montage.collage")
FPS, SR = C.FPS, C.SAMPLE_RATE
MIN_S, MAX_S, TOTAL_MAX, N_MAX = 1.0, 3.4, 10.0, 4
ROUGE, CREME, ENCRE, NUIT = (206, 22, 26), (246, 240, 226), (18, 18, 22), (10, 15, 28)

PROMPT = """Voici ce que dit l'auteur d'une vidéo (langue : {lang}), phrase par phrase, avec le numéro de chaque phrase.
On ouvre la vidéo par un COLLAGE de quelques secondes : 3 ou 4 bouts de phrases, les paroles LES PLUS DURES et les plus choquantes qu'IL prononce,
enchaînés vite, pour que personne ne parte. Choisis-les dans TOUTE la vidéo (début, milieu, fin), du fort au plus fort : le dernier laisse sans voix.
Chaque bout :
- COPIÉ MOT POUR MOT, mots qui se suivent, {mots} mots ; un sens complet à lui seul (jamais un début ou une fin de phrase coupés, jamais un « il » ou
  un « ça » que personne ne peut comprendre) ;
- dur par ce qu'il dit : un fait qui glace, un chiffre, une conséquence pour les gens, un verdict, une question qui dérange. Jamais une phrase tiède,
  une annonce (« écoutez ça », « regardez »), une salutation, une citation d'un auteur célèbre, ni un texte que l'auteur lit ou attribue à quelqu'un ;
- il porte sur LE sujet de la vidéo, chacun apporte une idée différente ;
- il sort de son contexte : s'il accuse une personne ou une entreprise NOMMÉE, garde dans le bout les mots qui attribuent (« selon… », « d'après… »),
  sinon choisis-en un autre. Un bout ne doit jamais faire dire à l'auteur autre chose que ce qu'il dit dans la vidéo.
"fort" : LE mot du bout qui frappe le plus (un seul mot, copié).  "note" : 0 à 10 (10 = on ne peut pas passer à autre chose). Moins de 7 : ne le donne pas.
Réponds en JSON : {{"bouts": [{{"phrase": numéro, "texte": "…", "fort": "…", "note": n}}]}} — 3 à 6 bouts, dans l'ordre où les jouer.

{phrases}"""
ANNONCE = re.compile(r"(?i)\b(?:[ée]coute[zr]?|regarde[zr]?|bienvenue|bonjour|abonne\w*|journal du non|listen|watch this|ascoltate|guardate)\b|اسمع|استمع|شاهد|أهلا|مرحبا|اشترك")


# ------------------------------------------------------------------ 1. choisir les paroles
def _jet(t: str) -> list:
    return [x for x in norm(t).split() if x]


def _trouver(texte: str, toks: list, interdit: list) -> tuple | None:
    """Indices (premier mot, dernier mot) de `texte` dans la voix : suite exacte (un seul mot différent toléré)."""
    cible = _jet(texte)
    n = len(cible)
    if n < 2:
        return None
    meilleur = None
    for i in range(len(toks) - n + 1):
        faux = sum(a != b[0] for a, b in zip(cible, toks[i:i + n]))
        if faux <= (1 if n >= 5 else 0) and toks[i][0] == cible[0]:
            a, b = toks[i][1], toks[i + n - 1][1]
            if any(a <= y and x <= b for x, y in interdit):
                continue
            if meilleur is None or faux < meilleur[0]:
                meilleur = (faux, a, b)
    return meilleur[1:] if meilleur else None


def choisir(demander_json, words: list, sents: list, lang: str, debut_s: float = 20.0, eviter: list | None = None) -> list:
    """[{"w0", "w1", "t0", "t1", "fort", "mots": [(texte, t0)]}] : 2 à 4 bouts, ou [] (rien d'assez fort). Aucun bout pris dans les premières
    secondes (on les entend juste après), ni dans `eviter` (textes lus : citation, document)."""
    if len(words) < 120 or not sents:
        return []
    d0, fin = words[0]["t0"] + debut_s, words[-1]["t1"] - 6.0
    evites = [_n for _n in (norm(x) for x in eviter or []) if len(_n) > 12]
    ok = [s for s in sents if s["t0"] >= d0 and s["t1"] <= fin and len(s["text"].split()) >= 3
          and not any(norm(s["text"]) in e or e in norm(s["text"]) for e in evites)]
    if len(ok) < 6:
        return []
    L = "\n".join(f"[{s['i']}] {s['text']}" for s in ok)
    if len(L) > 60000:                                     # très longue vidéo : répartie sur toute la durée, jamais seulement le début
        pas = math.ceil(len(L) / 60000)
        L = "\n".join(f"[{s['i']}] {s['text']}" for k, s in enumerate(ok) if k % (pas * 12) < 12)
    j = demander_json(PROMPT.format(lang=lang, mots="3 à 10" if lang != "ar" else "3 à 8", phrases=L))
    toks = [(x, k) for k, w in enumerate(words) for x in _jet(str(w["w"]))]
    par = {s["i"]: s for s in ok}
    out = []
    lus = {s["i"] for s in sents} - set(par)
    pris = [(s["w0"], s["w1"]) for s in sents if s["i"] in lus and any(norm(s["text"]) in e or e in norm(s["text"]) for e in evites)]
    for b in (j or {}).get("bouts") or [] if isinstance(j, dict) else []:
        try:
            s, texte, note = par.get(int(b.get("phrase"))), str(b.get("texte") or ""), float(b.get("note") or 0)
        except (TypeError, ValueError):
            continue
        if note < 7 or not texte.strip() or ANNONCE.search(texte):
            continue
        zone = [t for t in toks if s["w0"] - 3 <= t[1] <= s["w1"] + 12] if s else []
        r = (_trouver(texte, zone, pris) if zone else None) or _trouver(texte, toks, pris)
        if not r:
            continue
        a, z = r
        t0, t1 = words[a]["t0"], words[z]["t1"]
        if t0 < d0 or t1 > fin or not (MIN_S * 0.7 <= t1 - t0 <= MAX_S + 0.6):
            continue
        # coupe dans le blanc entre deux mots : jamais un mot voisin entendu
        av = words[a - 1]["t1"] if a else t0 - 1
        ap = words[z + 1]["t0"] if z + 1 < len(words) else t1 + 1
        pris.append((a, z))
        fort = norm(str(b.get("fort") or ""))
        out.append({"w0": a, "w1": z, "a": max(t0 - 0.07, (av + t0) / 2), "b": min(t1 + 0.14, (ap + t1) / 2), "note": note,
                    "mots": [(str(w["w"]).strip(), w["t0"]) for w in words[a:z + 1]], "fort": fort})
        if len(out) == N_MAX:
            break
    while sum(x["b"] - x["a"] for x in out) > TOTAL_MAX and len(out) > 2:
        out.remove(min(out[:-1], key=lambda x: x["note"]))  # le dernier (le plus fort) reste
    return out if len(out) >= 2 else []


# VIDÉO COURTE (02/01/2027, Build Video) : UNE seule phrase, la plus forte — plusieurs feraient répéter la vidéo à elle-même
COURTE_MIN_S, COURTE_MAX_TOTAL = 25.0, 178.0                # trop court pour reprendre une phrase ; au-delà de 3 min ce n'est plus un Short
PROMPT_COURTE = """Voici ce que dit l'auteur d'une vidéo COURTE (langue : {lang}), phrase par phrase, avec le numéro de chaque phrase.
On veut faire entendre, avant tout le reste, UN SEUL bout : la parole la plus dure, la plus choquante qu'IL prononce, pour que personne ne parte.
Le bout :
- COPIÉ MOT POUR MOT, mots qui se suivent, {mots} mots ; un sens complet à lui seul (jamais un début ou une fin de phrase coupés, jamais un « il » ou un « ça »
  que personne ne peut comprendre) ;
- dur par ce qu'il dit : un fait qui glace, un chiffre, une conséquence pour les gens, un verdict, une question qui dérange. Jamais une phrase tiède, une annonce
  (« écoutez ça », « regardez »), une salutation, une citation d'un auteur célèbre, ni un texte qu'il lit ou attribue à quelqu'un ;
- il sort de son contexte : s'il accuse une personne ou une entreprise NOMMÉE, garde les mots qui attribuent (« selon… », « d'après… »), sinon choisis-en un autre ;
  il ne fait jamais dire à l'auteur autre chose que ce qu'il dit dans la vidéo.
"debut" : note de 0 à 10 de la PREMIÈRE phrase de la vidéo comme accroche (« {premiere} »), sans indulgence.
"bouts" : 1 à 3 propositions, la meilleure d'abord, avec "fort" (LE mot qui frappe le plus, copié) et "note" (0 à 10). Moins de 7 : ne le donne pas.
Réponds en JSON : {{"debut": n, "bouts": [{{"phrase": numéro, "texte": "…", "fort": "…", "note": n}}]}}

{phrases}"""


def choisir_courte(demander_json, words: list, sents: list, lang: str) -> tuple:
    """([un bout] ou [], raison). Rien si la vidéo commence déjà par plus fort, ou si rien n'est assez fort."""
    if len(sents) < 4 or len(words) < 35:
        return [], "trop peu de paroles"
    d0 = words[0]["t0"] + 5.0                               # la phrase reprise ne doit pas être entendue deux fois de suite
    ok = [s for s in sents[1:-1] if s["t0"] >= d0 and len(s["text"].split()) >= 3]      # la dernière phrase, c'est ta chute : gardée intacte
    if not ok:
        return [], "trop peu de paroles"
    fin = sents[-1]["t0"] + 0.05
    j = demander_json(PROMPT_COURTE.format(lang=lang, mots="3 à 9" if lang != "ar" else "3 à 7", premiere=sents[0]["text"][:200],
                                           phrases="\n".join(f"[{s['i']}] {s['text']}" for s in ok)))
    if not isinstance(j, dict):
        return [], "réponse IA illisible"
    try:
        debut = float(j.get("debut") or 0)
    except (TypeError, ValueError):
        debut = 0.0
    toks = [(x, k) for k, w in enumerate(words) for x in _jet(str(w["w"]))]
    vus = 0
    for b in j.get("bouts") or []:
        try:
            texte, note = str(b.get("texte") or ""), float(b.get("note") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if note < 7 or not texte.strip() or ANNONCE.search(texte):
            continue
        vus += 1
        if debut >= note:
            return [], "ta première phrase est déjà la plus forte"
        r = _trouver(texte, toks, [])
        if not r:
            continue
        a, z = r
        t0, t1 = words[a]["t0"], words[z]["t1"]
        if t0 < d0 or t1 > fin or not (MIN_S * 0.8 <= t1 - t0 <= MAX_S):
            continue
        av = words[a - 1]["t1"] if a else t0 - 1
        ap = words[z + 1]["t0"] if z + 1 < len(words) else t1 + 1
        return [{"w0": a, "w1": z, "a": max(t0 - 0.07, (av + t0) / 2), "b": min(t1 + 0.14, (ap + t1) / 2), "note": note,
                 "mots": [(str(w["w"]).strip(), w["t0"]) for w in words[a:z + 1]], "fort": norm(str(b.get("fort") or ""))}], ""
    return [], "phrase choisie introuvable mot pour mot, ou trop longue" if vus else "aucune phrase assez forte"


def preparer_courte(demander_json, src, words: list, sents: list, lang: str, work) -> tuple:
    """(Collage d'une seule phrase ou None, note). Ne lève jamais d'erreur."""
    try:
        b, pourquoi = choisir_courte(demander_json, words, sents, lang)
        if not b:
            return None, f"💥 vidéo courte : pas de phrase choc ajoutée ({pourquoi})"
        c = Collage(src, b, work)
        return c, f"💥 vidéo courte : ta phrase la plus forte au début ({c.duree:.1f} s) : « {c.textes()[0]} »"
    except Exception as e:  # noqa: BLE001
        log.warning("phrase choc impossible (%s) : vidéo sans elle", e)
        return None, f"⚠ phrase choc impossible ({type(e).__name__}) : vidéo gardée telle quelle"


# ------------------------------------------------------------------ 2. les papiers
def _dechire(w: int, h: int, rng, amp: float = 7.0) -> Image.Image:
    """Masque d'un papier déchiré (bords irréguliers)."""
    def bord(n):
        k = max(4, n // 26)
        gros = np.interp(np.arange(n), np.linspace(0, n, k), rng.uniform(-amp, amp, k))
        fin = np.interp(np.arange(n), np.linspace(0, n, max(6, n // 7)), rng.uniform(-amp / 3, amp / 3, max(6, n // 7)))
        return gros + fin + amp + 2
    hx, bx, gy, dy = bord(w), bord(w), bord(h), bord(h)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    m = (yy > hx[None, :]) & (yy < h - bx[None, :]) & (xx > gy[:, None]) & (xx < w - dy[:, None])
    return Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8))


def _papier(w: int, h: int, couleur, rng) -> Image.Image:
    g = rng.normal(0, 5, (h // 2 + 1, w // 2 + 1)).astype(np.float32)
    g = np.asarray(Image.fromarray(g).resize((w, h), Image.BILINEAR))
    a = np.clip(np.array(couleur, np.float32)[None, None] + g[:, :, None], 0, 255).astype(np.uint8)
    return Image.fromarray(a)


def _ombre(m: Image.Image, pad: int, force: float = 0.55) -> Image.Image:
    o = Image.new("L", (m.width + 2 * pad, m.height + 2 * pad), 0)
    o.paste(m, (pad, pad))
    o = o.filter(ImageFilter.GaussianBlur(pad / 2.4)).point(lambda v: int(v * force))
    r = Image.new("RGBA", o.size, (0, 0, 0, 0))
    r.putalpha(o)
    return r


def _fond(W: int, H: int, rng, decor: list, cote: int) -> Image.Image:
    """Bleu nuit, trame d'imprimerie, aplat rouge, et les pages du document (s'il y en a) en morceaux déchirés."""
    im = _papier(W, H, NUIT, rng)
    d = ImageDraw.Draw(im)
    pas = max(10, W // 130)
    for y in range(0, H, pas):
        for x in range(0, W, pas):
            k = 1 - min(1.0, math.hypot(x - (W if cote else 0), y - H) / (0.75 * math.hypot(W, H)))
            r = pas * 0.42 * k
            if r > 0.7:
                d.ellipse((x - r, y - r, x + r, y + r), fill=(38, 52, 86))
    b = _papier(int(W * (0.62 if W > H else 0.95)), int(H * (0.34 if W > H else 0.26)), ROUGE, rng).convert("RGBA")
    b.putalpha(_dechire(b.width, b.height, rng, 12))
    b = b.rotate(-5 if cote else 5, expand=True, resample=Image.BICUBIC)
    im.paste(b, (int(W * (0.45 if cote else -0.08)), int(H * (0.52 if W > H else 0.30))), b)
    for k, pg in enumerate(decor[:2]):
        try:
            g = pg.convert("L").convert("RGB")
            s = (W * (0.42 if W > H else 0.8)) / g.width
            g = g.resize((int(g.width * s), int(g.height * s)))
            y0 = 0 if g.height < H else int(rng.uniform(0, 0.3) * (g.height - H))
            g = g.crop((0, y0, g.width, min(g.height, y0 + int(H * 0.72))))
            g = Image.blend(g, Image.new("RGB", g.size, CREME), 0.18).convert("RGBA")
            g.putalpha(_dechire(g.width, g.height, rng, 10))
            g = g.rotate(float(rng.uniform(-9, 9)), expand=True, resample=Image.BICUBIC)
            im.paste(g, (int((W * 0.02 if (k + cote) % 2 == 0 else W * 0.98 - g.width)), int(H * (0.06 + 0.2 * k))), g)
        except Exception:  # noqa: BLE001 - décor en plus, jamais indispensable
            continue
    vign = Image.new("L", (W // 8, H // 8), 0)
    ImageDraw.Draw(vign).ellipse((-W // 40, -H // 40, W // 8 + W // 40, H // 8 + H // 40), fill=255)
    vign = vign.filter(ImageFilter.GaussianBlur(W // 60)).resize((W, H))
    return Image.composite(im, Image.blend(im, Image.new("RGB", (W, H), (0, 0, 0)), 0.6), vign)


def _etiquettes(mots: list, fort: str) -> list:
    """[(texte, instant, fort?)] : les petits mots restent collés au suivant ; un nombre n'est jamais séparé."""
    out, cur, t = [], "", None
    for k, (m, t0) in enumerate(mots):
        m = re.sub(r"^[«»“”\"(]+|[«»“”\"),;:.…]+$", "", m).strip()
        if not m:
            continue
        f = bool(fort) and (norm(m) == fort or fort in norm(m).split())
        if f and cur:
            out.append((cur, t, False))
            cur, t = "", None
        t = t0 if t is None else t
        cur = f"{cur} {m}".strip()
        suiv = mots[k + 1][0] if k + 1 < len(mots) else ""
        nombre = bool(re.search(r"\d$", m) and re.match(r"^[\d%€$]", suiv))
        if f or (len(cur.replace(" ", "")) >= 5 and not nombre) or len(cur.split()) >= 3:
            out.append((cur, t, f))
            cur, t = "", None
    if cur:
        out.append((cur, t, False))
    if out and not any(x[2] for x in out):                 # mot fort non retrouvé : le plus long
        k = max(range(len(out)), key=lambda i: len(out[i][0]))
        out[k] = (out[k][0], out[k][1], True)
    return out


def _poser_mots(tuiles: list, zone: tuple, rng, rtl: bool, haut: int) -> list:
    """Papiers découpés (un par groupe de mots), rangés en lignes dans la zone : [(image RGBA, cx, cy, instant)]."""
    x, y, w, h = zone
    d = ImageDraw.Draw(Image.new("L", (4, 4)))
    for taille in range(haut, 25, -4):
        lignes, cur, lc = [], [], 0
        faits = []
        for k, (t, t0, f) in enumerate(tuiles):
            s = int(taille * (1.3 if f else 1.0))
            fo = P._font("sans", s, True, t)
            tt = t.upper() if not P.has_rtl(t) else t
            # encre réelle du mot (accents, queues des lettres arabes) : toujours centrée, jamais coupée par le bord du papier
            g = Image.new("L", (int(P.tw(d, tt, fo) + 2 * s), 4 * s), 0)
            P.draw_lines(ImageDraw.Draw(g), [tt], fo, s, (s, s, g.width - 2 * s, 2 * s), 255, align="center")
            g = g.crop(g.getbbox() or (0, 0, s, s))
            lw = int(g.width + s * 0.62)
            lh = int(max(s * 1.42, g.height + s * 0.52))
            faits.append((tt, t0, f, s, g, lw, lh, k))
        larg = max(a[5] for a in faits)
        if larg > w:
            continue
        for a in faits:
            if cur and lc + a[5] + 12 > w:
                lignes.append(cur)
                cur, lc = [], 0
            cur.append(a)
            lc += a[5] + 12
        lignes.append(cur)
        ht = sum(max(a[6] for a in li) * 0.98 for li in lignes)
        if ht <= h:
            break
    out, yy = [], y + (h - ht) / 2
    for li in lignes:
        lw, lh = sum(a[5] + 12 for a in li) - 12, max(a[6] for a in li)
        xx = x + (w - lw) / 2
        for a in (reversed(li) if rtl else li):
            tt, t0, f, s, fo, tw_, th_, k = a
            fond, encre = (ROUGE, (255, 255, 255)) if f else (((44, 50, 66), CREME) if k % 3 == 2 else (CREME, ENCRE))
            p = _papier(tw_, th_, fond, rng).convert("RGBA")
            p.paste(Image.new("RGBA", fo.size, encre + (255,)), ((tw_ - fo.width) // 2, (th_ - fo.height) // 2), fo)
            m = _dechire(tw_, th_, rng, max(2.5, s / 24))
            p.putalpha(m)
            pad = max(8, s // 7)
            o = _ombre(m, pad)
            o.alpha_composite(p, (pad, pad - pad // 3))
            o = o.rotate(float(rng.uniform(-2.6, 2.6)), expand=True, resample=Image.BICUBIC)
            out.append((o, xx + tw_ / 2, yy + lh / 2, t0))
            xx += tw_ + 12
        yy += lh * 0.98
    return out


# ------------------------------------------------------------------ 3. ton image à cet instant
def _images(src: Path, a: float, n: int, larg: int = 1280) -> np.ndarray | None:
    from .util import probe
    i = probe(src)
    w, h = int(i["w"]), int(i["h"])
    s = min(1.0, larg / max(w, h))
    w2, h2 = int(w * s) // 2 * 2, int(h * s) // 2 * 2
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{n / FPS + 0.5:.3f}", "-i", str(src), "-an", "-vf",
                        f"fps={FPS},scale={w2}:{h2},setsar=1", "-frames:v", str(n), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True, timeout=300)
    f = np.frombuffer(r.stdout, np.uint8)
    k = len(f) // (w2 * h2 * 3)
    if k < 3:
        return None
    f = f[:k * w2 * h2 * 3].reshape(k, h2, w2, 3)
    return f if k >= n else np.concatenate([f, np.repeat(f[-1:], n - k, 0)])


def _visage(f: np.ndarray) -> tuple | None:
    """Visage principal (x, y, l, h) médian sur l'extrait ; None si on ne le voit pas presque tout le temps."""
    try:
        from .cadrage import _detecteur
        voir, vus = _detecteur(), []
        ks = np.linspace(0, len(f) - 1, 7).astype(int)
        for k in ks:
            g = voir(f[k][:, :, ::-1].copy())
            if g:
                vus.append(max(g, key=lambda v: v[2] * v[3]))
        if len(vus) < 5:
            return None
        v = np.median(np.array([x[:4] for x in vus], np.float32), 0)
        return tuple(float(x) for x in v) if v[2] >= 0.045 * f.shape[2] else None
    except Exception:  # noqa: BLE001
        return None


def _cadre(f: np.ndarray, v: tuple | None, r: float) -> tuple:
    """Fenêtre de découpe (x, y, l, h) au rapport r : la tête ENTIÈRE et les épaules, jamais coupée ; sans visage : le centre."""
    H, W = f.shape[1:3]
    if v is None:
        w = min(W, H * r)
        return ((W - w) / 2, (H - w / r) / 2, w, w / r)
    x, y, l, h = v
    hh = h * 2.2
    ww = max(hh * r, l * 1.9)
    k = min(1.0, W / ww, H / (ww / r))
    ww *= k
    hh = ww / r
    y0 = min(max(0, y - 0.52 * h), H - hh)
    if y0 + hh < y + h * 1.05:                              # fenêtre trop plate : le visage d'abord
        y0 = max(0, min(H - hh, y + h * 0.5 - hh / 2))
    return (min(max(0, x + l / 2 - ww / 2), W - ww), y0, ww, hh)


_COURBE = None


def _gravure(im: np.ndarray, trame: np.ndarray) -> np.ndarray:
    """Photo de journal : noir et blanc contrasté, encre bleu nuit → papier crème, trame légère."""
    global _COURBE
    if _COURBE is None:
        x = np.linspace(0, 1, 256)
        c = np.clip(0.5 + (x - 0.47) * 1.5, 0, 1)
        c = c * c * (3 - 2 * c) * 0.55 + c * 0.45
        _COURBE = (np.array(ENCRE, np.float32)[None] * (1 - c[:, None]) + np.array(CREME, np.float32)[None] * c[:, None])
    g = (im[:, :, 0] * 0.35 + im[:, :, 1] * 0.5 + im[:, :, 2] * 0.15 + trame).clip(0, 255).astype(np.uint8)
    return _COURBE[g].astype(np.uint8)


def _ease(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


def _poser(img: np.ndarray, o: np.ndarray, x: int, y: int, alpha: float = 1.0) -> None:
    H, W = img.shape[:2]
    h, w = o.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
    if x1 <= x0 or y1 <= y0:
        return
    p = o[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32)
    m = p[:, :, 3:] / 255 * alpha
    img[y0:y1, x0:x1] = (img[y0:y1, x0:x1] * (1 - m) + p[:, :, :3] * m).astype(np.uint8)


# ------------------------------------------------------------------ 4. la vidéo du collage
class Collage:
    def __init__(self, src, bouts: list, work, decor: list | None = None):
        self.src, self.bouts, self.work = Path(src), bouts, Path(work)
        self.work.mkdir(parents=True, exist_ok=True)
        self.decor = decor or []
        self.n = [max(2, int(round((b["b"] - b["a"]) * FPS))) for b in bouts]
        self.n[-1] += 6                                     # le dernier mot a le temps de frapper
        self.duree = sum(self.n) / FPS
        self._faits: dict = {}

    def textes(self) -> list:
        return [" ".join(m for m, _ in b["mots"]) for b in self.bouts]

    def video(self, W: int, H: int) -> Path:
        if (W, H) in self._faits:
            return self._faits[(W, H)]
        import cv2
        out = self.work / f"collage_{W}x{H}.mp4"
        p = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                              "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                             stdin=subprocess.PIPE)
        horiz = W > H
        try:
            for k, (b, n) in enumerate(zip(self.bouts, self.n)):
                rng = np.random.default_rng(1000 + 17 * k + b["w0"])
                cote = k % 2                                 # ta photo à droite, puis à gauche, puis à droite…
                f = _images(self.src, b["a"], n)
                v = _visage(f) if f is not None else None
                sombre = f is None or float(f[::5].mean()) < 14   # écran noir : pas de photo, les mots prennent toute la place
                tuiles = _etiquettes(b["mots"], b["fort"])
                rtl = any(P.has_rtl(t) for t, _, _ in tuiles)
                if sombre:
                    ph = None
                    zone = (int(W * 0.08), int(H * 0.12), int(W * 0.84), int(H * 0.74))
                elif horiz:
                    pw, phh = int(W * (0.40 if v else 0.46)), int(H * (0.90 if v else 0.62))
                    ph = (W - pw - int(W * 0.04) if cote == 0 else int(W * 0.04), int(H * 0.06 if v else H * 0.19), pw, phh)
                    zl = W - pw - int(W * 0.095)                # tout le reste de la largeur
                    zone = (int(W * 0.03) if cote == 0 else pw + int(W * 0.065), int(H * 0.09), zl, int(H * 0.80))
                else:
                    ph = (int(W * 0.07), int(H * 0.07), int(W * 0.86), int(H * (0.47 if v else 0.36)))
                    zone = (int(W * 0.06), int(H * 0.53), int(W * 0.88), int(H * 0.29))
                fond = np.asarray(_fond(W, H, rng, self.decor[k % len(self.decor):] + self.decor[:k % len(self.decor)] if self.decor else [], cote)).copy()
                if ph:
                    m = np.asarray(_dechire(ph[2], ph[3], rng, 11), np.float32)[:, :, None] / 255
                    bd = 14                                   # bord blanc du papier, sous la photo
                    mb = _dechire(ph[2] + 2 * bd, ph[3] + 2 * bd, rng, 9)
                    pap = _papier(ph[2] + 2 * bd, ph[3] + 2 * bd, CREME, rng).convert("RGBA")
                    pap.putalpha(mb)
                    o = _ombre(mb, 34, 0.7)
                    o.alpha_composite(pap, (34, 22))
                    _poser(fond, np.asarray(o), ph[0] - bd - 34, ph[1] - bd - 22)
                    cx, cy, cw, ch = _cadre(f, v, ph[2] / ph[3])
                    yy, xx = np.mgrid[0:ph[3], 0:ph[2]]
                    trame = ((np.sin(xx * 1.15) + np.sin(yy * 1.15)) * 7).astype(np.float32)
                papiers = [(np.asarray(i), x, y, t) for i, x, y, t in _poser_mots(tuiles, zone, rng, rtl, int((0.155 if horiz else 0.082) * H))]
                for i in range(n):
                    t = b["a"] + i / FPS
                    img = fond.copy()
                    if ph:
                        z = 1.0 - 0.06 * i / max(1, n)          # avance lente vers toi
                        w_, h_ = cw * z, ch * z
                        x_, y_ = cx + (cw - w_) / 2, cy + (ch - h_) * 0.35
                        g = f[i][int(y_):int(y_ + h_), int(x_):int(x_ + w_)]
                        g = cv2.resize(g, (ph[2], ph[3]), interpolation=cv2.INTER_CUBIC)
                        g = _gravure(g, trame)
                        zo = img[ph[1]:ph[1] + ph[3], ph[0]:ph[0] + ph[2]]
                        img[ph[1]:ph[1] + ph[3], ph[0]:ph[0] + ph[2]] = (zo * (1 - m) + g * m).astype(np.uint8)
                    for j_, (o, x, y, t0) in enumerate(papiers):
                        dt = t - (t0 - 0.07)                  # le mot arrive pile quand tu le dis
                        if dt < 0:
                            continue
                        e = _ease(dt / 0.13)
                        s = 1.32 - 0.32 * e
                        q = o if s < 1.004 else cv2.resize(o, None, fx=s, fy=s, interpolation=cv2.INTER_LINEAR)
                        _poser(img, q, int(x - q.shape[1] / 2), int(y - q.shape[0] / 2), min(1.0, 0.35 + e))
                    if i < 4:                                 # arrivée du papier : la page glisse d'un coup, sans éclair blanc
                        img = np.roll(img, int((1 - _ease((i + 1) / 4)) * W * 0.05) * (1 if cote else -1), axis=1)
                    p.stdin.write(img.tobytes())
            p.stdin.close()
            if p.wait() or not out.exists():
                raise RuntimeError("ffmpeg")
        except BaseException:
            p.kill()
            raise
        self._faits[(W, H)] = out
        return out

    def son(self, main_wav: Path, out: Path | None = None) -> Path:
        """Ta voix (celle du montage, déjà traitée) + un coup sourd et un froissement de papier, très bas, à chaque bout."""
        out = out or self.work / "collage.wav"
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(main_wav), "-vn", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True)
        x = np.frombuffer(r.stdout, np.float32).reshape(-1, 2)
        bufs = []
        for k, (b, n) in enumerate(zip(self.bouts, self.n)):
            N = n * SR // FPS
            a0, n_v = int(b["a"] * SR), int((b["b"] - b["a"]) * SR)
            p = np.zeros((N, 2), np.float32)
            v = x[a0:a0 + min(n_v, N)].copy()
            fd = min(len(v) // 4, int(0.018 * SR))
            if fd:
                v[:fd] *= np.linspace(0, 1, fd, dtype=np.float32)[:, None]
                v[-fd:] *= np.linspace(1, 0, fd, dtype=np.float32)[:, None]
            p[:len(v)] = v
            t = np.arange(min(N, int(0.4 * SR))) / SR
            coup = np.sin(2 * np.pi * (46 * t + 9 * (1 - np.exp(-t * 22)) / 22 * 4)) * np.exp(-t * 11) * 0.11 * np.minimum(1, t / 0.004)
            p[:len(t)] += coup.astype(np.float32)[:, None]
            try:
                from .document import _souffle
                s = _souffle(min(N, int(0.22 * SR)), 40 + k) * 0.6
                p[:len(s)] += s[:, None]
            except Exception:  # noqa: BLE001
                pass
            bufs.append(p)
        y = np.clip(np.concatenate(bufs), -0.98, 0.98)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes((y * 32767).astype(np.int16).tobytes())
        return out


def preparer(demander_json, src, words: list, sents: list, lang: str, work, decor: list | None = None, eviter: list | None = None,
             debut_s: float = 20.0) -> tuple:
    """(Collage ou None, note pour le rapport). Ne lève jamais d'erreur."""
    try:
        b = choisir(demander_json, words, sents, lang, debut_s, eviter)
        if not b:
            return None, "💥 pas de collage choc au début : aucune suite de phrases assez fortes retrouvée mot pour mot (ou vidéo trop courte)"
        c = Collage(src, b, work, decor)
        log.info("Collage choc : %d bouts, %.1f s : %s", len(b), c.duree, " | ".join(c.textes()))
        return c, f"💥 collage choc au début ({c.duree:.0f} s) : " + " · ".join(f"« {t} »" for t in c.textes())
    except Exception as e:  # noqa: BLE001
        log.warning("collage choc impossible (%s) : vidéo sans collage", e)
        return None, f"⚠ collage choc impossible ({type(e).__name__}) : vidéo montée sans lui"


# ------------------------------------------------------------------ PDF / photo commentés
def pages_document(data: dict, dossier) -> tuple:
    """([images des pages les plus dures], [textes lus : jamais dans le collage])."""
    imgs, vus = [], []
    for it in list(data.get("ouvertures") or []) + list(data.get("passages") or []):
        if it.get("page") not in vus:
            vus.append(it.get("page"))
    par = {p.get("n"): Path(dossier) / str(p.get("image")) for p in data.get("pages") or []}
    for n in vus[:3] or list(par)[:1]:
        if n in par and par[n].exists():
            im = Image.open(par[n]).convert("RGB")
            im.thumbnail((1400, 1400))
            imgs.append(im)
    return imgs, [str(it.get(k) or "") for it in list(data.get("ouvertures") or []) + list(data.get("passages") or []) for k in ("lu", "citation")]


def fin_ouverture(data: dict, words: list) -> float | None:
    """Instant où tu as fini de lire le passage choc d'ouverture du document (None : pas retrouvé → collage tout au début)."""
    from .document import _jetons_voix, aligner
    voix, cur, fin = _jetons_voix(words), 0.0, None
    for o in (data.get("ouvertures") or [])[:3]:
        a = aligner(str(o.get("lu") or ""), voix, cur)
        if a and a["t1"] - words[0]["t0"] < 75:
            cur = fin = a["t1"]
    return fin


def blanc_apres(words: list, t: float) -> float:
    """Milieu du blanc après le mot qui finit à t (la formule « fin de citation » qui suit tout de suite est laissée avec la lecture)."""
    for k, w in enumerate(words[:-1]):
        if w["t1"] >= t - 0.05:
            if words[k + 1]["t0"] - w["t1"] >= 0.25:             # tu marques une pause juste après ta lecture
                return (w["t1"] + words[k + 1]["t0"]) / 2
            for j in range(k, min(k + 7, len(words) - 1)):      # jusqu'à la fin de la phrase
                if re.search(r"[.!?…؟»]$", str(words[j]["w"]).strip()) and words[j + 1]["t0"] - words[j]["t1"] >= 0.12:
                    return (words[j]["t1"] + words[j + 1]["t0"]) / 2
            return (w["t1"] + words[k + 1]["t0"]) / 2
    return t


# ------------------------------------------------------------------ 5. vidéo déjà finie (Faceless, Build Video)
def _inserer_tout(video: Path, c: Collage, t: float) -> bool:
    """Ancienne méthode, en secours : toute la vidéo est réencodée (long). Le fichier n'est remplacé que si tout est bon."""
    from .util import probe
    i = probe(video)
    W, H, d0 = int(i["w"]), int(i["h"]), float(i["duration"])
    cv, ca = c.video(W // 2 * 2, H // 2 * 2), c.son(video)
    tmp = video.with_name(video.stem + ".collage-tmp.mp4")
    n = f"scale={W // 2 * 2}:{H // 2 * 2},fps={FPS},format=yuv420p,setsar=1"
    au = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    g, segs = [f"[1:v]{n}[cv]", f"[2:a]{au}[ca]"], ""
    if t > 0.05:
        g += [f"[0:v]trim=0:{t:.3f},setpts=PTS-STARTPTS,{n}[v0]", f"[0:a]atrim=0:{t:.3f},asetpts=PTS-STARTPTS,{au},afade=t=out:st={max(0, t - 0.06):.3f}:d=0.06[a0]"]
        segs = "[v0][a0]"
    g += [f"[0:v]trim=start={t:.3f},setpts=PTS-STARTPTS,{n}[v1]", f"[0:a]atrim=start={t:.3f},asetpts=PTS-STARTPTS,{au},afade=t=in:d=0.05[a1]",
          f"{segs}[cv][ca][v1][a1]concat=n={3 if segs else 2}:v=1:a=1[v][a]"]
    # vidéo longue : débit plafonné pour rester sous 2 Go (limite des releases GitHub), sans deuxième encodage ensuite
    plafond = int(1.9e9 * 8 / (d0 + c.duree) * 0.97) - 192_000
    limite = ["-maxrate", str(plafond), "-bufsize", str(plafond * 2)] if 500_000 < plafond < 20_000_000 else []
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video), "-i", str(cv), "-i", str(ca), "-filter_complex", ";".join(g), "-map", "[v]",
                        "-map", "[a]", "-map_metadata", "0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", *limite, "-pix_fmt", "yuv420p", "-c:a", "aac",
                        "-b:a", "192k", "-movflags", "+faststart", str(tmp)], capture_output=True, text=True)
    if r.returncode or not tmp.exists() or abs(float(probe(tmp)["duration"]) - d0 - c.duree) > 0.6:
        log.warning("collage : assemblage refusé (%s)", (r.stderr or "durée inattendue")[-200:])
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(video)
    return True


def _flux(video: Path) -> tuple:
    """(en-tête H.264 en hexadécimal, couleurs, réglages x264 lus dans la vidéo)"""
    import json
    import re
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=extradata,codec_name,time_base,color_range,color_space,color_transfer,color_primaries,chroma_location",
                        "-show_data", "-of", "json", str(video)], capture_output=True, text=True, timeout=120)
    st = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
    hexa = "".join(x for l in str(st.get("extradata") or "").splitlines() if ":" in l for x in l.split(":", 1)[1].strip().split("  ")[0].split())
    with open(video, "rb") as f:                       # réglages de l'encodeur : au début des images (en-tête ou fin de fichier selon la vidéo)
        tete = f.read(6_000_000)
    m = re.search(rb"x264 - core.{0,200}?options: ([ -~]{80,1500})", tete, re.S)
    opt = dict(x.split("=", 1) for x in m.group(1).decode("ascii", "ignore").split() if "=" in x) if m else {}
    return st, hexa, opt


def _inserer_leger(video: Path, c: Collage, t: float) -> bool:
    """02/01/2027 : seules les quelques secondes autour du collage sont encodées ; TOUT le reste est copié tel quel (ni perte, ni
    attente). Avant, 13 minutes étaient réencodées deux fois pour 8 secondes d'effet, et la machine GitHub y est morte deux fois.
    False = recollage impossible à garantir (autre encodeur, en-tête différent…) ; la vidéo n'est alors pas touchée."""
    from .util import probe
    i = probe(video)
    W, H, d0 = int(i["w"]), int(i["h"]), float(i["duration"])
    st, entete, opt = _flux(video)
    if st.get("codec_name") != "h264" or not entete or not opt or opt.get("open_gop") not in (None, "0"):
        return False
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags", "-read_intervals", f"{max(0, t - 30):.3f}%+70",
                        "-of", "csv=p=0", str(video)], capture_output=True, text=True, timeout=300)
    cles = sorted(float(l.split(",")[0]) for l in r.stdout.splitlines() if ",K" in l and l.split(",")[0] not in ("", "N/A"))
    K = next((k for k in cles if k >= t + 0.2), None)      # reprise de la copie : première image complète après le collage
    if K is None or K > d0 - 1:
        return False
    K0 = max((k for k in cles if k <= t - 0.2), default=0.0) if t > 0.05 else 0.0      # avant elle aussi, tout est copié
    D0 = max(0.0, K0 - 0.01)                               # lecture juste avant l'image clé : l'arrondi n'en perd jamais une
    cv, ca = c.video(W, H), c.son(video)
    tmp = video.with_name(video.stem + ".collage-tmp.mp4")
    debut_ = video.with_name(video.stem + ".collage-debut.mp4")
    tete_, queue, son_ = (video.with_name(f"{video.stem}.collage-{x}") for x in ("tete.mp4", "queue.mp4", "son.m4a"))
    liste = video.with_name(video.stem + ".collage-liste.txt")
    param = [f"{f}={st[k]}" for k, f in (("color_range", "range"), ("color_primaries", "color_primaries"), ("color_transfer", "color_trc"), ("color_space", "colorspace"))
             if st.get(k) not in (None, "unknown")]
    n = f"scale={W}:{H},fps={FPS},format=yuv420p,setsar=1" + (",setparams=" + ":".join(param) if param else "")
    au = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    avant = t > 0.05

    def ff(*a, timeout=1800) -> bool:
        q = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, a)], capture_output=True, text=True, timeout=timeout)
        if q.returncode:
            log.warning("collage : %s", q.stderr[-200:])
        return not q.returncode
    try:
        g, seg = [f"[1:v]{n}[cv]"], ""
        if avant:
            g.append(f"[0:v]trim=0:{t - D0:.3f},setpts=PTS-STARTPTS,{n}[v0]")
            seg = "[v0]"
        g += [f"[0:v]trim=start={t - D0:.3f}:end={K - D0 - 0.004:.3f},setpts=PTS-STARTPTS,{n}[v1]", f"{seg}[cv][v1]concat=n={3 if avant else 2}:v=1:a=0,fps={FPS},settb=1/{FPS}[v]"]
        coul = [x for k, o in (("color_range", "-color_range"), ("color_space", "-colorspace"), ("color_transfer", "-color_trc"), ("color_primaries", "-color_primaries"), ("chroma_location", "-chroma_sample_location"))
                if st.get(k) not in (None, "unknown", "unspecified") for x in (o, st[k])]
        vbv = []
        if float(opt.get("vbv_maxrate") or 0) > 0:
            vbv = ["-maxrate", f"{opt['vbv_maxrate']}k", "-bufsize", f"{opt['vbv_bufsize']}k"]
        # même encodeur, mêmes réglages : l'en-tête doit être IDENTIQUE octet pour octet, sinon on ne recolle pas
        ordre = {"7": "medium", "2": "veryfast", "6": "fast", "4": "faster", "8": "slow"}
        pareil = False
        for preset in dict.fromkeys([ordre.get(opt.get("subme"), "medium"), "medium", "veryfast"]):
            if not ff(*(["-ss", f"{D0:.3f}"] if K0 else []), "-t", f"{K - K0 + 1:.3f}", "-i", video, "-i", cv, "-filter_complex", ";".join(g), "-map", "[v]", "-c:v", "libx264", "-preset", preset,
                      "-crf", opt.get("crf", "19"), *vbv, "-g", opt.get("keyint", "250"), *coul, "-pix_fmt", "yuv420p", "-r", FPS,
                      "-video_track_timescale", str(st.get("time_base") or "1/15360").split("/")[-1], tete_):
                return False
            if _flux(tete_)[1] == entete:
                pareil = True
                break
            log.debug("en-tête %s : %s ≠ %s", preset, _flux(tete_)[1], entete)
        if not pareil:
            log.info("collage : en-tête vidéo différent → recollage sans réencodage impossible")
            return False
        a = [f"[1:a]{au}[ca]", f"[0:a]atrim=start={t:.3f},asetpts=PTS-STARTPTS,{au},afade=t=in:d=0.05[a1]"]
        if avant:
            a.append(f"[0:a]atrim=0:{t:.3f},asetpts=PTS-STARTPTS,{au},afade=t=out:st={max(0, t - 0.06):.3f}:d=0.06[a0]")
        a.append(f"{'[a0]' if avant else ''}[ca][a1]concat=n={3 if avant else 2}:v=0:a=1[a]")
        if not ff("-vn", "-i", video, "-i", ca, "-filter_complex", ";".join(a), "-map", "[a]", "-c:a", "aac", "-b:a", "192k", son_):
            return False
        if not ff("-ss", f"{K + 0.01:.3f}", "-noaccurate_seek", "-i", video, "-map", "0:v:0", "-c", "copy", "-avoid_negative_ts", "make_zero", queue):
            return False
        if K0 and not ff("-i", video, "-map", "0:v:0", "-c", "copy", "-frames:v", round(K0 * FPS), debut_):
            return False
        liste.write_text("".join(f"file '{x.resolve()}'\n" for x in ([debut_] if K0 else []) + [tete_, queue]), encoding="utf-8")
        if not ff("-f", "concat", "-safe", "0", "-i", liste, "-i", son_, "-i", video, "-map", "0:v:0", "-map", "1:a:0", "-map_metadata", "2", "-c", "copy",
                  "-movflags", "+faststart", tmp):
            return False

        def images(f) -> int:
            q = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(f)],
                               capture_output=True, text=True, timeout=600)
            return int(q.stdout.strip().strip(",") or 0)
        # preuves avant de remplacer : durée, nombre exact d'images, et les deux raccords se décodent sans la moindre erreur
        attendu = images(video) + images(cv)
        joint = float(probe(tete_)["duration"])
        q = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0, K0 - 3):.3f}", "-i", str(tmp), "-t", f"{joint + 8:.3f}", "-f", "null", "-"], capture_output=True, text=True, timeout=600)
        if abs(float(probe(tmp)["duration"]) - d0 - c.duree) > 0.25 or abs(images(tmp) - attendu) > 2 or q.returncode or q.stderr.strip():
            log.warning("collage : recollage refusé au contrôle (%s)", (q.stderr or "durée ou images inattendues")[-160:])
            return False
        tmp.replace(video)
        log.info("collage : posé sans réencoder la vidéo (%.0f s encodées sur %.0f)", joint, d0)
        return True
    except Exception as e:  # noqa: BLE001 - jamais bloquant
        log.warning("collage : recollage impossible (%s)", str(e)[:160])
        return False
    finally:
        for f in (debut_, tete_, queue, son_, liste, tmp):
            f.unlink(missing_ok=True)


def inserer(video: Path, c: Collage, t: float) -> bool:
    """Glisse le collage dans une vidéo finie, à l'instant t. Le fichier n'est remplacé que si tout est bon."""
    from .util import probe
    if _inserer_leger(video, c, t):
        return True
    if float(probe(video)["duration"]) > 420:               # vidéo longue : jamais de réencodage complet pour un effet de 8 secondes
        log.warning("collage : non posé (recollage rapide impossible sur cette vidéo longue) → vidéo gardée telle quelle")
        return False
    return _inserer_tout(video, c, t)


def sans_collage(src: Path, dst: Path, c0: float, c1: float) -> bool:
    """Copie de la vidéo SANS le collage : les Shorts sont cherchés là-dedans (sinon tes paroles y seraient deux fois, et un Short
    pourrait démarrer au milieu du collage)."""
    from .util import probe
    d0 = float(probe(src)["duration"])
    tmp = dst.with_name(dst.stem + ".sans-tmp.mp4")
    e = f"not(between(t,{c0 - 0.001:.3f},{c1 - 0.02:.3f}))"
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-vf", f"select='{e}',setpts=N/{FPS}/TB", "-af", f"aselect='{e}',asetpts=N/SR/TB",
                        "-map_metadata", "0", "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+faststart", str(tmp)], capture_output=True, text=True)
    if r.returncode or not tmp.exists() or abs(float(probe(tmp)["duration"]) - (d0 - (c1 - c0))) > 0.5:
        log.warning("version sans collage impossible : %s", (r.stderr or "")[-160:])
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(dst)
    return True


def decaler_chapitres(texte: str, t: float, d: float) -> str:
    """« 1:42 Titre » → décalé de d secondes s'il vient après t (0:00 reste à 0:00)."""
    def un(m):
        p = [int(x) for x in m.group(1).split(":")]
        s = sum(x * 60 ** k for k, x in enumerate(reversed(p)))
        if s < max(1.0, t - 0.5):
            return m.group(0)
        s = int(round(s + d))
        return (f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}") + m.group(2)
    return re.sub(r"(?m)^(\d{1,2}:\d{2}(?::\d{2})?)(\s+\S)", un, texte)


def _mots_finaux(mots: list, cuts: list) -> list:
    """Temps de ta voix → temps dans la vidéo montée (chaque extrait inséré décale la suite)."""
    def t(x):
        return x + sum(float(c.get("dur") or 0) for c in cuts if float(c.get("voiceAt") or 0) <= x + 0.01)
    out = []
    for w in mots:
        a, b = float(w["t0"]), float(w["t1"])
        d = t(a) - a
        out.append({"w": str(w.get("w") or w.get("word") or "").strip(), "t0": a + d, "t1": b + d})
    return [w for w in out if w["w"]]


def main(argv=None) -> int:
    import argparse
    import os
    ap = argparse.ArgumentParser(description="Collage choc dans une vidéo déjà montée (Faceless, Build Video)")
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--mots", required=True, help="transcription de ta voix {lang, words:[{w,t0,t1}]}")
    ap.add_argument("--spec", default="", help="plan du montage (extraits insérés : cuts) ; {nom} = nom de la vidéo sans « explainer- »")
    ap.add_argument("--images", default="", help="vidéo d'où vient ton image (même minutage), sinon la vidéo montée")
    ap.add_argument("--document", default="")
    ap.add_argument("--langue", default="")
    ap.add_argument("--fiches", nargs="*", default=[], help="fichiers texte dont les chapitres sont à décaler")
    ap.add_argument("--work", default="/tmp/collage")
    ap.add_argument("--courtes", action="store_true", help="vidéo courte (Short) : UNE phrase choc au début (Build Video) ; sans cette option, rien")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    notes = []
    try:
        from . import ai as IA
        from .transcribe import sentences
        from .util import load_json, probe
        if (os.environ.get("COLLAGE_CHOC") or "oui").strip().lower() == "non":
            return 0
        tr = load_json(a.mots, {}) or {}
        lang = (a.langue or tr.get("lang") or "fr")[:2]
        ia, memo = IA.AI(), {}

        def demander(q):                                 # horizontal + vertical : mêmes paroles, une seule demande
            if "r" not in memo:
                memo["r"] = ia.json(q)
            return memo["r"]
        decale = None
        for v in map(Path, a.videos):
            if not v.exists():
                continue
            i = probe(v)
            courte = float(i["duration"]) < 100 or (i["h"] > i["w"] and float(i["duration"]) <= 180)
            if courte and a.courtes and not COURTE_MIN_S <= float(i["duration"]) <= COURTE_MAX_TOTAL - MAX_S:
                notes.append(f"{v.name} : vidéo de {float(i['duration']):.0f} s → pas de phrase choc ajoutée (moins de {COURTE_MIN_S:.0f} s, ou elle dépasserait 3 min)")
                continue
            if courte and not a.courtes:
                notes.append(f"{v.name} : vidéo courte (Short) → pas de collage")
                continue
            sp = load_json(a.spec.replace("{nom}", v.stem.replace("explainer-", "")), {}) if a.spec else {}
            cuts = (sp or {}).get("cuts") or []
            words = _mots_finaux(tr.get("words") or [], cuts)
            if not words:
                notes.append(f"{v.name} : transcription absente → pas de collage")
                continue
            sents = sentences([dict(w) for w in words])
            t = sum(float(c.get("dur") or 0) for c in cuts if c.get("opener") or float(c.get("voiceAt") or 0) <= 0.3)
            decor, lus, debut = [], [], 20.0
            if a.document and Path(a.document).exists():
                dd = load_json(a.document, {}) or {}
                decor, lus = pages_document(dd, Path(a.document).parent / "pages")
                f = fin_ouverture(dd, words)
                if f:
                    t = blanc_apres(words, f)
                    debut = t - words[0]["t0"] + 15
            image = a.images if a.images and Path(a.images).exists() else v
            if courte:
                c, note = preparer_courte(demander, image, words, sents, lang, Path(a.work) / v.stem)
            else:
                c, note = preparer(demander, image, words, sents, lang, Path(a.work) / v.stem, decor, lus, debut)
            if c and not inserer(v, c, t):
                c, note = None, "⚠ collage préparé mais non posé (assemblage refusé) : vidéo gardée telle quelle"
            notes.append(f"{v.name} — {note}")
            if c:
                decale = (t, c.duree)
        if decale:
            for f in map(Path, a.fiches):
                if f.exists():
                    txt = f.read_text(encoding="utf-8")
                    if f.suffix == ".json":
                        import json
                        j = json.loads(txt)
                        if isinstance(j.get("description"), str):
                            j["description"] = decaler_chapitres(j["description"], *decale)
                        f.write_text(json.dumps(j, ensure_ascii=False, indent=1), encoding="utf-8")
                    else:
                        f.write_text(decaler_chapitres(txt, *decale), encoding="utf-8")
    except Exception as e:  # noqa: BLE001 - jamais bloquant
        notes.append(f"⚠ collage choc ignoré ({type(e).__name__} : {str(e)[:120]}) : vidéo gardée telle quelle")
    print("\n".join(notes))
    if os.environ.get("GITHUB_STEP_SUMMARY") and notes:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("### 💥 Collage choc\n" + "\n".join(f"- {n}" for n in notes) + "\n")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
