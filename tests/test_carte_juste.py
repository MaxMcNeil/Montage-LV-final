"""31/12/2026 : nom coupé, photo d'un homonyme, tête coupée, fin fade — valable pour tous les sujets et toutes les langues."""
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from montage import config as C, panels as P, photo_presse as pp


@pytest.mark.parametrize("texte", ["Montesquieu", "Anticonstitutionnellement", "Geschwindigkeitsbegrenzung", "HYDROXYCHLOROQUINE 1985",
                                   "المسؤولية الدستورية", "x" * 60])
@pytest.mark.parametrize("genre", ["serif", "sans"])
def test_aucun_mot_ne_deborde(texte, genre):
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    for larg in (420, 632, 900):
        f, lignes, _ = P.fit(d, texte, genre, larg, 420, 190, 60, 3, 1.08)
        if len(texte) < 60:
            assert all(P.tw(d, x, f) <= larg for x in lignes) and " ".join(lignes).replace("…", "")
    im = Image.new("RGB", (1000, 300))                      # dernier garde-fou : même un texte absurde reste dans sa boîte
    dd = ImageDraw.Draw(im)
    f, lignes, s = P.fit(dd, texte, genre, 500, 200, 190, 60, 3)
    P.draw_lines(dd, lignes, f, s, (250, 20, 500, 200), (255, 255, 255), align="center")
    x0, _, x1, _ = im.getbbox()
    assert x0 >= 240 and x1 <= 760


class IA:
    ok = True

    def __init__(self, vu, meme):
        self.vu, self.meme, self.vus = vu, meme, []

    def json(self, consigne, image=None, media_key=None, **k):
        self.vus.append(consigne)
        return dict(self.vu) if image else self.meme


BBC = {"nom_latin": "Alex Jones", "fiche": "femme, présentatrice de la BBC, Royaume-Uni", "certitude": 95, "photo_reelle": True}


def _photo(tmp_path):
    p = tmp_path / "p.jpg"
    Image.new("RGB", (640, 480), (90, 90, 90)).save(p)
    return p


@pytest.mark.parametrize("meme,attendu", [({"meme_personne": False, "certitude": 99}, False), ({"meme_personne": True, "certitude": 60}, False),
                                          (None, False), ({"meme_personne": True, "certitude": 95}, True)])
def test_homonyme_refuse(tmp_path, monkeypatch, meme, attendu):
    ia = IA(BBC, meme)
    monkeypatch.setattr(pp, "VERIF", ia)
    monkeypatch.setattr(pp, "TEXTE", ["Bonjour.", "Alex Jones, condamné à verser un milliard aux familles de Sandy Hook."])
    assert pp._vue_par_ia(_photo(tmp_path), "Alex Jones", "Animateur américain", "Alex Jones at the BBC") is attendu
    assert "Sandy Hook" in ia.vus[1] and "Animateur américain" in ia.vus[1] and "BBC" in ia.vus[1]


def test_photo_sans_visage_refusee(tmp_path):
    assert pp.visage_net(_photo(tmp_path)) is False


def test_visage_entier(monkeypatch):
    from montage import cadrage
    im = Image.new("RGB", (900, 1600), (20, 20, 20))
    ImageDraw.Draw(im).rectangle((400, 60, 520, 200), fill=(255, 0, 0))        # petit visage tout en haut d'une photo en pied
    monkeypatch.setattr(cadrage, "_detecteur", lambda: lambda a: [(400, 60, 120, 140)])
    for w, h in ((760, 520), (500, 700), (1000, 400)):
        r = P.cadrer_visage(im, w, h)
        rouge = Image.eval(r.getchannel("R"), lambda v: 255 if v > 200 else 0).getbbox()
        assert r.size == (w, h) and rouge[1] > 5 and rouge[3] < h - 5 and rouge[0] > 5 and rouge[2] < w - 5
        assert (rouge[3] - rouge[1]) > 0.2 * h                                  # et on la voit de près


def test_fin_jamais_fade():
    for t in ("Merci pour votre écoute, abonnez-vous.", "", None, "Thank you for watching, see you", "شكراً على المتابعة", "NON"):
        for lang in ("fr", "en", "it", "ar", "es", "de"):
            assert C.fin_forte(t, lang) == C.ui(lang, "outro")
            assert not C.FIN_FADE.search(C.ui(lang, "outro"))
    assert C.fin_forte("Et si c'était votre mari, sur ce lit ?", "fr").startswith("Et si")


@pytest.mark.parametrize("texte", ["+1 000 000 $", "4 000 morts", "1 200 000 €", "35 %"])
def test_nombre_jamais_coupe(texte):
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    _, lignes, _ = P.fit(d, texte, "serif", 632, 420, 190, 60, 3, 1.08)
    nombre = " ".join(texte.split()[:-1]) if texte.endswith("morts") else texte
    assert any(nombre in x.replace("\u00a0", " ") for x in lignes), lignes


def test_carte_de_texte_ne_bloque_pas(monkeypatch, tmp_path):
    """01/01/2027 : le présentateur à côté de la carte « Alex Jones » (sans photo) avait bloqué une bonne vidéo."""
    from montage import controle_final as CF
    import subprocess
    v = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x180:d=20:r=5", str(v)], check=True)
    for photo, n in ((False, 0), (True, 1)):
        def ia(q, img, photo=photo):
            if "planche" in q:
                return {"problemes": [{"image": 1, "type": "mauvaise_personne", "pourquoi": "x"}]}
            return {"mauvaise_personne": True, "photo_legendee": photo, "certitude": 99, "pourquoi": "x"}
        assert len(CF.controler(ia, v, "sujet")["bloquants"]) == n
