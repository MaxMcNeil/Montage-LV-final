"""Cahier des charges Short (29/12/2026)."""
from montage import short_com as S


def test_pauses_retirees_et_mots_gardes():
    mots = [{"w": "un", "t0": 0.1, "t1": 0.4}, {"w": "deux", "t0": 0.45, "t1": 1.9}, {"w": "trois", "t0": 1.95, "t1": 2.3}]
    plans = S.plan_montage(mots, 3.0, [], [], [(0.8, 1.8)])       # pause sous « deux », mot étiré par la transcription
    assert sum(p["n"] for p in plans) / S.FPS < 1.6
    assert [m["w"] for m in S.mots_de_sortie(plans, mots, [])] == ["un", "deux", "trois"]


def test_son_atypique_ne_vide_pas_le_short():
    assert S.serrer([(0, 10)], [(0.5, 9.5)]) == [(0, 10)]


def test_titre_jamais_sur_la_tete_ni_sous_l_interface():
    for tete in ((150, 800), (0, 1000), (900, 1500), (320, 700)):
        for haut in (120, 290):
            y, h = S.place_titre(tete, haut)
            assert y >= 290 and y + h <= 1110 and h >= 100
            if tete[1] < 950:
                assert y >= tete[1] or y + h <= tete[0]


def test_extrait_coupe_compte_une_seule_fois():
    plans = S.plan_montage([{"w": "a", "t0": 0, "t1": 1}], 2.0, [(0.5, 10, 15)], [(1, 4)], [], [(2, 2.5), (12, 12.6)])
    assert [p["role"] for p in plans if p["type"] == "clip"].count("extrait") == 1
