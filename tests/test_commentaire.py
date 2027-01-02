"""Mode « commentaire d'une vidéo » : attribution blindée des « écoutez ça » aux passages du prompteur."""
import json
from types import SimpleNamespace as NS

from montage import commentaire as COM


def W(text):
    out, t = [], 0.0
    for w in text.split():
        out.append({"w": w, "t0": t, "t1": t + 0.3})
        t += 0.35
    return out


P = [
    {"n": 1, "start": 10, "end": 25, "titre": "Le carnet d'adresses", "annonce": "regardez ce qu'il dit sur le carnet d'adresses des invités"},
    {"n": 2, "start": 40, "end": 55, "titre": "L'avion privé", "annonce": "maintenant l'avion privé et les vols vers l'île"},
    {"n": 3, "start": 70, "end": 88, "titre": "Le juge", "annonce": "et voilà ce que le juge a répondu au procureur"},
]


def occ_at(words, *idx):
    return [{"w0": i, "w1": i + 1, "phrase": "écoutez ça", "t0": words[i]["t0"]} for i in idx]


def test_ordre_du_script():
    w = W("bonjour " * 20 + "écoutez ça " + "suite " * 20 + "écoutez ça " + "suite " * 20 + "écoutez ça fin")
    ks = [i for i, x in enumerate(w) if x["w"] == "écoutez"]
    r = COM.attribuer(occ_at(w, *ks), w, P)
    assert [p["n"] for _, p, _ in r] == [1, 2, 3]


def test_passage_saute_recale_par_annonce():
    txt = "on passe tout de suite à l'avion privé et les vols vers l'île écoutez ça " + "x " * 30 + \
          "et voilà ce que le juge a répondu au procureur écoutez ça"
    w = W(txt)
    ks = [i for i, x in enumerate(w) if x["w"] == "écoutez"]
    r = COM.attribuer(occ_at(w, *ks), w, P)
    assert [p["n"] for _, p, _ in r] == [2, 3]
    assert "sauté" in r[0][2]


def test_ecoutez_ca_en_trop_ne_lance_rien():
    w = W(" ".join(["mot écoutez ça"] * 5))
    ks = [i for i, x in enumerate(w) if x["w"] == "écoutez"]
    r = COM.attribuer(occ_at(w, *ks), w, P)
    assert [p and p["n"] for _, p, _ in r] == [1, 2, 3, None, None]


def test_charger(tmp_path):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"video": "x.mp4", "passages": [P[2], {"n": 9, "start": 5, "end": 3}, P[0]]}))
    d = COM.charger(f)
    assert [p["n"] for p in d["passages"]] == [1, 3]
    assert COM.charger(tmp_path / "absent.json") is None
    f.write_text("{pas du json")
    assert COM.charger(f) is None


def test_video_commentee_prefixe_chaine():
    att = [{"kind": "video", "name": "02_clip.mp4", "duration": 999},
           {"kind": "video", "name": "01_Jeffrey_Epstein.mp4", "duration": 300}]
    assert COM.video_commentee(att, {"video": "Jeffrey Epstein.mp4"})["name"] == "01_Jeffrey_Epstein.mp4"
    assert COM.video_commentee(att, {"video": "autre.mp4"}) is None          # liste faite pour une autre vidéo
    assert COM.video_commentee(att, {})["name"] == "02_clip.mp4"


def _segs():
    from montage.timeline import Atom, Segment
    def plan(a, b):
        return Segment("full", atoms=[Atom(a, b)], n=round((b - a) * 30))

    def ext(a, b, n):
        return Segment("insert", n=round((b - a) * 30), insert={"commentaire": True, "asset": {"clip": (a, b)},
                       "passage": {"n": n, "titre": f"t{n}", "qui": "L'avocat"}})
    segs, t = [plan(0, 20), ext(10, 18, 1), plan(20, 60), ext(30, 38, 2), plan(60, 63)], 0.0
    for s in segs:
        s.out0 = t
        t += s.dur
    return segs


def test_la_video_continue_puis_la_place_est_libre(monkeypatch, tmp_path):
    """31/12/2026 : plus d'image arrêtée du passage suivant pendant une minute entière."""
    monkeypatch.setattr(COM, "bande_titres", lambda *a: 0.0)
    monkeypatch.setattr(COM, "_image", lambda *a: None)
    monkeypatch.setattr(COM, "panneau", lambda p, spec, *a: {"label": spec.get("titre") or "", "_spec": (spec, 0, (16, 9))})
    monkeypatch.setattr("montage.render._dims", lambda a: (16, 9))
    monkeypatch.setattr(COM, "visage_dans", lambda p, a, b: a + 1)
    avant = _segs()
    out, st = COM.animer(_segs(), {"path": "x", "duration": 60}, "h", tmp_path, [10, 30])
    assert [(s.kind, (s.panel or {}).get("v", {}).get("type"), round(s.dur)) for s in out] == [
        ("full", None, 15), ("split", "avant", 5), ("insert", None, 8), ("split", "suite", 8), ("full", None, 27), ("split", "avant", 5),
        ("insert", None, 8), ("split", "suite", 3)]
    assert sum(s.n for s in out) == sum(s.n for s in avant) and st["suite"] == 2          # pas une image de décalage
    assert all(abs(a.out0 + a.dur - b.out0) < 1e-6 for a, b in zip(out, out[1:]))
    paroles = [(x.a, x.b) for s in out for x in s.atoms]
    assert all(abs(a[1] - b[0]) < 1e-6 for a, b in zip(paroles, paroles[1:]))
    monkeypatch.setattr(COM, "visage_dans", lambda p, a, b: None)                          # article, graphique : jamais montré seul
    out, st = COM.animer(_segs(), {"path": "x", "duration": 60}, "h", tmp_path, [10, 30])
    assert [s.kind for s in out] == ["full", "insert", "full", "insert", "full"]


def test_suite_jamais_dans_un_autre_extrait():
    assert COM.suite_possible(18, [10, 30], 60) == 8 and round(COM.suite_possible(18, [10, 22], 60), 1) == 1.9
    assert COM.suite_possible(59, [10], 60) < 1.1


def test_etiquettes_lisibles():
    for t in ("tiktok-174515", "ssstik.io_1798732975536", "01_croise_x_face_y", "VID_20261230_1412", "1798732975536"):
        assert COM.nom_lisible(t) == "Vidéo commentée"
    assert COM.nom_lisible("Alex Jones - DEATH CULT LEADER DR. ANTHONY FAUCI HAS BEEN FO") == "Alex Jones"
    assert COM.nom_lisible("C-SPAN") == "C-SPAN" and COM.nom_lisible("tiktok-1", "ar") == COM.COMMENTEE["ar"]

    class IA:
        def json(self, *a, **k):
            return {"qui": [{"n": 0, "etiquette": "Bill Gates, sur son plateau"}, {"n": 1, "etiquette": "Anthony Fauci, au Sénat"}]}
    d = {"passages": [{"source": "tiktok-1", "titre": "a"}, {"source": "tiktok-1", "titre": "Anthony Fauci se tait"}]}
    COM.identites(IA(), d, "fr")
    assert [p["qui"] for p in d["passages"]] == ["Vidéo commentée", "Anthony Fauci, au Sénat"]      # nom que rien ne prouve : refusé


def test_recherche_photo_par_le_nom():
    from montage.photo_presse import _noms, nom_seul
    assert _noms(nom_seul("Anthony Fauci Senate hearing testimony mask", "Dr Anthony Fauci")) == ["fauci"]
    assert nom_seul("Ursula von der Leyen discours", "") == "Ursula von der Leyen"


def test_pack_pose_des_animations_en_mode_commentaire():
    from montage import pack
    A = lambda a, b: NS(a=a, b=b, xin=0)   # noqa: E731
    segs, t = [], 0.0
    for k in range(10):   # 10 plans « toi + vidéo en pause » de 30 s, chacun avec une vraie coupe au milieu
        s = NS(kind="split", out0=t, n=30 * 30, atoms=[A(k * 40, k * 40 + 15), A(k * 40 + 20, k * 40 + 35)],
               panel={"persistent": True, "v": {"kind": "commentaire"}})
        s.dur = 30.0
        segs.append(s)
        t += 30
    ev = pack.plan(segs, [], [], 300.0, "essai")
    kinds = [e["kind"] for e in ev]
    assert "raccord" in kinds and "cta" in kinds


# Annonces que le prompteur (OSINT-teleprompter-, mode commentaire) écrit dans le script, par langue : le Montage DOIT
# les reconnaître (sinon la vidéo commentée ne repart jamais). Garder en phase avec DECLENCHEUR du prompteur.
PROMPTEUR = {"fr": "écoutez ça", "en": "listen to this", "it": "ascoltate questo", "es": "escuchen esto",
             "de": "hört euch das an", "pt": "ouçam isto", "ar": "اسمعوا هذا"}


def test_declencheurs_du_prompteur_reconnus():
    from montage.keywords import find_occurrences
    for lg, p in PROMPTEUR.items():
        w = W(f"bon alors {p}. et la suite")
        occ = find_occurrences(w)
        assert len(occ) == 1 and occ[0]["short"], (lg, p, occ)


# ---------- 02/01/2027 : aucun passage oublié, même si « écoutez ça » est mal entendu ----------
def _joue(txt, passages=P):
    from montage.keywords import find_occurrences
    w = W(txt)
    return [(p and p["n"], round(o["t0"], 1), why) for o, p, why in COM.ancrer(find_occurrences(w), w, passages, SCRIPT)], w


SCRIPT = """▶ COMMENTAIRE
une première phrase très dure pour ouvrir ce sujet grave, regardez ce qu'il dit sur le carnet d'adresses des invités
🎬 Écoutez ça !
[ ne pas lire — on entend : « des noms » ]
voilà des noms que personne ne voulait donner au public depuis des années. maintenant l'avion privé et les vols vers l'île
🎬 Écoutez ça !
[ ne pas lire ]
des dizaines de vols avec des gens connus à bord sans aucun contrôle. et voilà ce que le juge a répondu au procureur
🎬 Écoutez ça !
[ ne pas lire ]
fin du sujet et question ouverte pour vous ce soir"""
_T = ("bla " * 25 + "regardez ce qu'il dit sur le carnet d'adresses des invités écoutez ça " + "voilà des noms que personne ne voulait donner au public depuis des années. "
      + "maintenant l'avion privé et les vols vers l'île {} " + "des dizaines de vols avec des gens connus à bord sans aucun contrôle. " + "et voilà ce que le juge a répondu au procureur écoutez ça fin du sujet et question ouverte pour vous ce soir")


def test_annonce_mal_entendue_passage_quand_meme_joue_a_sa_place():
    for faux in ("et coûte sa", "", "écoute sa va"):
        r, w = _joue(_T.format(faux))
        assert [n for n, _, _ in r] == [1, 2, 3], (faux, r)
        ile = next(x for x in w if x["w"] == "l'île")
        assert abs(r[1][1] - ile["t0"]) < 1.5


def test_passage_pas_lu_jamais_invente_ni_decale():
    r, _ = _joue(_T.format("écoutez ça").replace("maintenant l'avion privé et les vols vers l'île écoutez ça", "je passe")
                  .replace("des dizaines de vols avec des gens connus à bord sans aucun contrôle.", ""))
    assert [n for n, _, _ in r if n] == [1, 3]


def test_script_pas_suivi_reste_a_l_oreille():
    r, _ = _joue("mot " * 20 + "écoutez ça " + "mot " * 20 + "écoutez ça fin")
    assert [n for n, _, _ in r] == [1, 2]
