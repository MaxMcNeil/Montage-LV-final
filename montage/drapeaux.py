"""Drapeaux des miniatures de la chaîne ARABE (règle du 20/12/2026, pour tous les workflows) : toute miniature arabe
affiche quelque part le drapeau du pays dont parle la vidéo. Dessins officiels : medias/drapeaux/<code>.png
(rendus depuis flag-icons, licence MIT — jamais redessinés à la main). Aucun pays reconnu → aucun drapeau
(jamais un drapeau au hasard). Même détection que scripts/lib/drapeaux.mjs de Push-overlay."""
from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

DIR = Path(__file__).resolve().parent.parent / "medias" / "drapeaux"
GOLFE = {
    "sa": ["السعودية", "السعوديه", "الرياض", "جدة", "نيوم", "أرامكو", "ارامكو", "arabie saoudite", "saoudien", "saoudienne", "saudi", "riyad", "riyadh", "ksa", "aramco", "neom", "djeddah", "jeddah"],
    "ae": ["الإمارات", "الامارات", "أبوظبي", "ابوظبي", "دبي", "الشارقة", "émirats", "emirats", "emirati", "uae", "abu dhabi", "abou dabi", "dubai", "dubaï"],
    "qa": ["قطر", "الدوحة", "القطري", "القطرية", "qatar", "qatari", "doha"],
    "kw": ["الكويت", "الكويتي", "الكويتية", "koweït", "koweit", "kuwait"],
    "om": ["سلطنة", "مسقط", "العماني", "العمانية", "مسندم", "خصب", "صلالة", "oman", "omanais", "omani", "mascate", "muscat"],
    "bh": ["البحرين", "المنامة", "البحريني", "bahreïn", "bahrein", "bahrain", "manama"],
}
AUTRES = {
    "ye": ["اليمن", "اليمني", "صنعاء", "عدن", "الحوثي", "الحوثيين", "الحوثيون", "yemen", "yémen", "houthi", "houthis"],
    "ir": ["إيران", "ايران", "الإيراني", "الإيرانية", "طهران", "iran", "téhéran", "tehran", "iranien"],
    "iq": ["العراق", "العراقي", "بغداد", "irak", "iraq", "bagdad"],
    "eg": ["مصر", "المصري", "القاهرة", "égypte", "egypte", "egypt"],
    "sy": ["سوريا", "سورية", "السوري", "دمشق", "syrie", "syria", "damas"],
    "lb": ["لبنان", "اللبناني", "بيروت", "liban", "lebanon", "beyrouth"],
    "ps": ["فلسطين", "الفلسطيني", "غزة", "palestine", "gaza"],
    "jo": ["الأردن", "الاردن", "الأردني", "jordanie", "jordan"],
    "tr": ["تركيا", "التركي", "أنقرة", "turquie", "turkey", "ankara"],
    "pk": ["باكستان", "الباكستاني", "إسلام آباد", "pakistan", "islamabad"],
    "us": ["أمريكا", "امريكا", "الأمريكي", "واشنطن", "الولايات المتحدة", "ترامب", "états-unis", "etats-unis", "washington", "trump"],
}


def _norm(s: str) -> str:
    s = re.sub(r"[\u064B-\u0670\u065F\u0640]", "", str(s or "").lower())
    s = re.sub(r"[أإآ]", "ا", s).replace("ى", "ي")
    return " " + re.sub(r"[^\w]+", " ", s) + " "


def _compte(n: str, kws) -> int:
    tot = 0
    for kk in {_norm(k).strip() for k in kws}:
        tot += len(re.findall(r"(?<= )(?:[وبلفك]?(?:ال)?)?" + re.escape(kk) + r"(?= )", n))
    return tot


def pays_de(*textes: str) -> list[str]:
    """1 ou 2 codes pays pour ces textes (titre, accroche, voix…) ; [] si aucun pays reconnu."""
    n = _norm(" \n ".join(t for t in textes if t))
    hits = [(c, _compte(n, kw)) for c, kw in GOLFE.items()]
    hits = [h for h in hits if h[1]]
    seul = _compte(n, ["عمان"])                     # « عمان » seul : Oman, sauf contexte jordanien (Amman)
    if seul and not _compte(n, AUTRES["jo"]):
        hits = [(c, v + seul) if c == "om" else (c, v) for c, v in hits] if any(c == "om" for c, _ in hits) else hits + [("om", seul)]
    if not hits:
        hits = [h for h in ((c, _compte(n, kw)) for c, kw in AUTRES.items()) if h[1]]
    hits.sort(key=lambda h: -h[1])
    if not hits:
        return []
    return [hits[0][0], hits[1][0]] if len(hits) > 1 and hits[1][1] >= hits[0][1] * 0.6 else [hits[0][0]]


def coller(canvas: Image.Image, codes: list[str], x_droite: int, y: int, largeur: int = 180) -> int:
    """Colle le(s) drapeau(x) en haut, alignés à droite sur x_droite. Renvoie la hauteur occupée (0 si rien)."""
    ims = [Image.open(DIR / f"{c}.png").convert("RGB") for c in codes if (DIR / f"{c}.png").exists()]
    if not ims:
        return 0
    h = round(largeur * 0.75)
    x = x_droite
    for im in ims:
        im = im.resize((largeur, h), Image.LANCZOS)
        x -= largeur
        m = Image.new("L", (largeur, h), 0)
        ImageDraw.Draw(m).rounded_rectangle((0, 0, largeur - 1, h - 1), radius=10, fill=255)
        ombre = Image.new("L", (largeur + 40, h + 40), 0)
        ImageDraw.Draw(ombre).rounded_rectangle((20, 26, largeur + 20, h + 26), radius=12, fill=190)
        ombre = ombre.filter(ImageFilter.GaussianBlur(10))
        canvas.paste((0, 0, 0), (x - 20, y - 20), ombre)
        ImageDraw.Draw(canvas).rounded_rectangle((x - 4, y - 4, x + largeur + 3, y + h + 3), radius=13, fill=(240, 240, 240))
        canvas.paste(im, (x, y), m)
        x -= 16
    return h
