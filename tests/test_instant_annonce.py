"""30/12/2026 : l'extrait part juste après « écoutez ça », jamais plusieurs phrases plus tard."""
from montage.keywords import find_occurrences, instant_annonce, vraies_annonces


def mots(txt, pas=0.4, trous=None):
    out, t = [], 0.0
    for i, w in enumerate(txt.split()):
        out.append({"w": w, "t0": round(t, 3), "t1": round(t + pas - 0.02, 3)})
        t += pas + (trous or {}).get(i, 0.0)
    return out


def test_sans_pause_reste_colle_a_l_annonce():
    w = mots("il parle écoutez ça " + "mot " * 60, trous={30: 1.0})      # seule vraie pause : 10 s plus loin
    o = find_occurrences(w)[0]
    t, franche = instant_annonce(w, [(12.0, 13.4)], o)
    assert not franche and w[3]["t1"] <= t <= w[4]["t0"]


def test_pause_juste_apres():
    w = mots("il parle écoutez ça puis je reprends", trous={3: 0.8})
    o = find_occurrences(w)[0]
    t, franche = instant_annonce(w, [(w[3]["t1"], w[4]["t0"])], o)
    assert franche and w[3]["t1"] < t < w[4]["t0"]


def test_annonce_enchainee_ne_vole_pas_la_place():
    w = mots("écoutez ça va changer un jour voilà le ministre écoutez ça ensuite je reprends", trous={10: 0.8})
    occ = find_occurrences(w)
    sil = [(w[10]["t1"], w[11]["t0"])]
    assert len(occ) == 2
    assert [o["w0"] for o in vraies_annonces(occ, w, sil, 1)] == [9]
    assert len(vraies_annonces(occ, w, sil, 2)) == 2


def test_arabe_singulier_et_vers():
    for p in ("اسمع هذا", "استمعوا إلى هذا", "اسمعوا لهذا"):
        assert find_occurrences(mots("كلام " + p))[0]["short"]
