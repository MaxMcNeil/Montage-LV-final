"""01/01/2027 : collage de ses paroles les plus dures (toutes les vidéos longues) et titres qui disent ce qu'on entend."""
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from montage import collage_choc as K, titres
from montage.transcribe import sentences


def voix(phrases, pas=0.32):
    w, t = [], 0.4
    for p in phrases:
        for m in p.split():
            w.append({"w": m, "t0": round(t, 3), "t1": round(t + pas - 0.05, 3)})
            t += pas
        t += 0.6
    return w


FR = [f"Voici une phrase tout à fait banale numéro {i} pour remplir le temps." for i in range(14)]
FR[6] = "Vingt médecins ont démissionné le même jour."
FR[8] = "Et personne ne paiera jamais pour ça."
FR[10] = "On laisse mourir les gens dans un couloir."
AR = [f"هذه جملة عادية جدا رقم {i} لملء الوقت في هذا الفيديو اليوم." for i in range(14)]
AR[6] = "عشرون طبيبا تركوا المستشفى في يوم واحد."
AR[9] = "لا أحد سيدفع الثمن أبدا."


def ia(*bouts):
    return lambda q: {"bouts": [{"phrase": n, "texte": t, "fort": f, "note": k} for n, t, f, k in bouts]}


@pytest.fixture
def video(tmp_path):
    v = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=75", "-f", "lavfi", "-i", "sine=f=180:d=75", "-shortest",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(v)], check=True)
    return v


def test_mot_pour_mot_seulement():
    w = voix(FR)
    s = sentences([dict(x) for x in w])
    b = K.choisir(ia((6, "Vingt médecins ont démissionné", "démissionné", 9), (8, "personne ne paiera jamais", "jamais", 8), (10, "On laisse mourir les gens", "mourir", 10),
                     (3, "une phrase jamais prononcée par lui", "x", 10), (4, "Voici une phrase tout à fait banale", "x", 3)), w, s, "fr", 5)
    assert [" ".join(m for m, _ in x["mots"]) for x in b] == ["Vingt médecins ont démissionné", "personne ne paiera jamais", "On laisse mourir les gens"]
    for x in b:                                             # jamais un mot voisin entendu
        assert not any(y["t0"] < x["b"] and y["t1"] > x["a"] for k, y in enumerate(w) if not x["w0"] <= k <= x["w1"])
    assert sum(x["b"] - x["a"] for x in b) <= K.TOTAL_MAX


@pytest.mark.parametrize("rep", [None, {}, {"bouts": None}, {"bouts": [{"phrase": "x"}]}, "texte"])
def test_ia_muette_jamais_bloquant(rep, tmp_path):
    w = voix(FR)
    c, note = K.preparer(lambda q: rep, tmp_path / "rien.mp4", w, sentences([dict(x) for x in w]), "fr", tmp_path)
    assert c is None and note


def test_rien_des_textes_lus_ni_des_annonces():
    w = voix(FR)
    s = sentences([dict(x) for x in w])
    b = K.choisir(ia((6, "Vingt médecins ont démissionné", "", 9), (8, "personne ne paiera jamais", "", 8), (10, "On laisse mourir les gens", "", 9)), w, s, "fr", 5,
                  eviter=[FR[6], FR[10]])
    assert b == []                                          # il ne reste qu'un bout : pas de collage
    assert K.ANNONCE.search("Écoutez ça") and K.ANNONCE.search("اسمعوا هذا") and not K.ANNONCE.search("On laisse mourir")


@pytest.mark.parametrize("phrases,bouts,lang", [
    (FR, ((6, "Vingt médecins ont démissionné", "démissionné", 9), (10, "On laisse mourir les gens", "mourir", 10)), "fr"),
    (AR, ((6, "عشرون طبيبا تركوا المستشفى", "عشرون", 9), (9, "لا أحد سيدفع الثمن أبدا", "أبدا", 10)), "ar")])
def test_insere_dans_une_video_finie(video, tmp_path, phrases, bouts, lang):
    w = voix(phrases)
    c, note = K.preparer(ia(*bouts), video, w, sentences([dict(x) for x in w]), lang, tmp_path / "c", [Image.new("RGB", (800, 1100), (250, 250, 250))], debut_s=5)
    assert c, note
    for W, H in ((640, 360), (360, 640)):
        v = c.video(W, H)
        n = int(subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(v)],
                               capture_output=True, text=True).stdout.strip().strip(","))
        assert n == sum(c.n)
    from montage.util import probe
    d0 = probe(video)["duration"]
    assert K.inserer(video, c, 4.0) and abs(probe(video)["duration"] - d0 - c.duree) < 0.3


def test_version_pour_les_shorts_sans_collage(video, tmp_path):
    from montage.util import probe
    d = tmp_path / "s.mp4"
    assert K.sans_collage(video, d, 8.0, 16.0) and abs(probe(d)["duration"] - (probe(video)["duration"] - 8)) < 0.3


def test_chapitres_decales():
    assert K.decaler_chapitres("0:00 Début\n1:42 Suite\n59:58 Fin\ntexte 1:00", 10, 8.6) == "0:00 Début\n1:51 Suite\n1:00:07 Fin\ntexte 1:00"


def test_temps_final_avec_extraits():
    w = K._mots_finaux([{"w": "a", "t0": 0.5, "t1": 1}, {"w": "b", "t0": 30, "t1": 31}], [{"voiceAt": 0, "dur": 12}, {"voiceAt": 20, "dur": 5}])
    assert w[0]["t0"] == 12.5 and w[1]["t0"] == 47


class Faux:
    def __init__(self, r):
        self.r = r

    def json(self, q):
        if isinstance(self.r, Exception):
            raise self.r
        return self.r


def _chap():
    return [{"s": 6, "title": "Projet de loi et libertés"}, {"s": 10, "title": "Questions financières"}]


def test_titres_relus_avec_la_voix():
    s = sentences([dict(x) for x in voix(FR)])
    c = _chap()
    titres.corriger(Faux({"titres": [{"n": 0, "titre": "Vingt médecins démissionnent le même jour", "preuve": "ont démissionné le même jour"},
                                     {"n": 1, "titre": "Le ministre avoue tout", "preuve": "le ministre avoue"}]}), "fr", s, c, "hôpital")
    assert c[0]["title"] == "Vingt médecins démissionnent le même jour" and not c[0].get("cache")
    assert c[1]["cache"]                                    # preuve jamais prononcée, ancien titre hors contexte : rien à l'écran


@pytest.mark.parametrize("r", [None, {}, RuntimeError("quota")])
def test_titres_sans_ia(r):
    s = sentences([dict(x) for x in voix(FR)])
    c = _chap() + [{"s": 11, "title": "Mourir dans un couloir"}]
    c[2]["s"] = 10
    titres.corriger(Faux(r), "fr", s, c, "")
    assert c[0]["cache"] and c[1]["cache"] and not c[2].get("cache")


# ------------------------------------------------------------------ vidéo courte : UNE seule phrase (02/01/2027, Build Video)
CFR = ["Ce matin je suis allé à l'hôpital.", "Il y avait beaucoup de monde partout.", "On laisse mourir les gens dans un couloir.", "Et moi je regardais ça sans bouger.",
       "Vingt médecins sont partis le même jour.", "Alors dites-moi, c'est qui le prochain ?"]
CAR = ["اليوم رحت إلى المستشفى مع أبي.", "كان فيه ناس كثير في كل مكان.", "يتركون الناس تموت في الممر.", "وأنا كنت أشوف وما أقدر أتحرك.", "عشرون طبيبا تركوا المستشفى في يوم.", "طيب قولوا لي مين الجاي؟"]


def _court(j, ph=CFR, lg="fr"):
    w = voix(ph)
    return K.choisir_courte(lambda q: j, w, sentences([dict(x) for x in w]), lg)


def test_courte_une_seule_phrase():
    b, _ = _court({"debut": 3, "bouts": [{"texte": "On laisse mourir les gens", "fort": "mourir", "note": 9}, {"texte": "Vingt médecins sont partis", "fort": "Vingt", "note": 8}]})
    assert len(b) == 1 and [m for m, _ in b[0]["mots"]] == "On laisse mourir les gens".split()
    b, _ = _court({"debut": 2, "bouts": [{"texte": "يتركون الناس تموت في الممر", "fort": "تموت", "note": 9}]}, CAR, "ar")
    assert len(b) == 1


@pytest.mark.parametrize("j", [{"debut": 9, "bouts": [{"texte": "On laisse mourir les gens", "fort": "x", "note": 9}]}, {"debut": 1, "bouts": [{"texte": "jamais dit par lui", "note": 10}]},
                               {"debut": 1, "bouts": [{"texte": "c'est qui le prochain", "note": 10}]}, {"debut": 1, "bouts": [{"texte": "allé à l'hôpital", "note": 10}]},
                               {"debut": 1, "bouts": [{"texte": "On laisse mourir les gens", "note": 5}]}, {"debut": 1, "bouts": ["x", None]}, None, "texte", {}])
def test_courte_rien_plutot_que_mauvais(j):
    b, pourquoi = _court(j)
    assert b == [] and pourquoi


@pytest.mark.parametrize("option,ajout", [(["--courtes"], True), ([], False)])
def test_courte_en_entier(option, ajout, tmp_path, monkeypatch):
    from montage import ai as IA
    from montage.util import probe
    v = tmp_path / "final.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=540x960:r=30:d=35", "-f", "lavfi", "-i", "sine=f=180:d=35", "-shortest",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(v)], check=True)
    d = float(probe(v)["duration"])
    (tmp_path / "t.json").write_text(json.dumps({"lang": "ar", "words": voix(CAR)}), encoding="utf-8")

    class Faux:
        def json(self, q):
            return {"debut": 2, "bouts": [{"texte": "يتركون الناس تموت في الممر", "fort": "تموت", "note": 9}]}
    monkeypatch.setattr(IA, "AI", Faux)
    K.main([str(v), "--mots", str(tmp_path / "t.json"), "--work", str(tmp_path / "w"), *option])
    p = float(probe(v)["duration"]) - d
    assert (1.0 < p < 4.0) if ajout else abs(p) < 0.05
    if ajout and Path("/tmp/voir").exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(p - 0.25), "-i", str(v), "-frames:v", "1", "-vf", "scale=450:-2", "/tmp/voir/court.png"], check=True)
