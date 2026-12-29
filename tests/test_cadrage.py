"""Dimensionnement (29/12/2026) : remplir l'écran, ne JAMAIS déformer, garder les visages."""
from montage import cadrage as K
from montage import short_com as S

CAS = [(1920, 1080), (1080, 1920), (720, 1280), (1440, 1080), (1080, 1080), (2560, 1080), (576, 1024), (640, 360)]
VIS = [None, (0.4, 0.2, 0.6, 0.6, 0.2), (0.05, 0.2, 0.95, 0.6, 0.2), (0.0, 0.0, 1.0, 1.0, 1.0), (0.8, 0.1, 0.95, 0.4, 0.15)]


def test_jamais_deforme_et_toujours_rempli():
    for w, h in CAS:
        for v in VIS:
            for pw, ph, hmin in ((1080, 960, 800), (1080, 1400, 1100), (1056, 944, 0)):
                f = K.fenetre(w, h, pw, ph, v, hmin)
                assert abs(f["nw"] / f["nh"] / (w / h) - 1) < 0.01                     # proportions exactes
                assert f["vw"] == pw and hmin <= f["vh"] <= ph
                assert 0 <= f["x"] <= f["nw"] - f["vw"] and 0 <= f["y"] <= f["nh"] - f["vh"]


def test_visage_decentre_reste_dans_la_fenetre():
    f = K.fenetre(1920, 1080, 1080, 960, (0.8, 0.1, 0.95, 0.4, 0.15), 800)
    assert f["x"] <= 0.8 * f["nw"] and 0.95 * f["nw"] <= f["x"] + 1080


def test_deux_personnes_eloignees_gardent_plus_de_largeur():
    a = K.fenetre(1920, 1080, 1056, 944, (0.4, 0.2, 0.6, 0.6, 0.2))
    b = K.fenetre(1920, 1080, 1056, 944, (0.1, 0.2, 0.9, 0.6, 0.2))
    assert b["vh"] < a["vh"] and b["nw"] - b["vw"] < a["nw"] - a["vw"]


def test_toi_jamais_deforme():
    import re
    for dims in ((720, 1280), (1920, 1080), (1080, 1080)):
        for ph in (960, 1120, 880):
            nw, nh = map(int, re.match(r"scale=(\d+):(\d+)", S.panneau_moi(dims, (0.4, 0.2, 0.1, 0.45), ph)).groups())
            assert abs(nw / nh / (dims[0] / dims[1]) - 1) < 0.01 and nw >= 1080 and nh >= ph
