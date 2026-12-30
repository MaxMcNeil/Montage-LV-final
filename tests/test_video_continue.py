"""La vidéo commentée continue sous la voix (sans visage), puis cartes ; horaires et son inchangés."""
from montage import cartes_short as K
from montage.document import prolonger


def test_la_video_continue_puis_cartes():
    p = K.programme(5, 35, True)
    assert p[0] == (5, 10.5, "video") and p[1][2] == "carte"
    assert p[-1][1] == 35 and all(b - a >= K.MINI for a, b, _ in p)


def test_repartir_garde_les_horaires():
    plans, t = [], 0.0
    for typ, a, b in (("clip", 2, 7), ("moi", 0, 4), ("moi", 4.3, 12), ("clip", 20, 25), ("moi", 12, 30)):
        n = round((b - a) * 30)
        plans.append({"type": typ, "a": a, "b": b, "t": round(t * 30) / 30, "n": n})
        t += n / 30
    q = K.repartir(plans, [])
    assert sum(x["n"] for x in q) == sum(x["n"] for x in plans)
    assert all(abs(x["t"] + x["n"] / 30 - y["t"]) < 1e-6 for x, y in zip(q, q[1:]))
    assert next(x for x in q if x["type"] == "moi")["fond"] == "video"
    for x in (x for x in q if x["type"] == "moi"):
        o = [p for p in plans if p["t"] - 1e-6 <= x["t"] < p["t"] + p["n"] / 30 - 1e-6][0]
        assert abs((x["a"] - o["a"]) - (x["t"] - o["t"])) < 1e-6


def test_document_prolonge_sans_chevauchement():
    e = [{"type": "citation", "debut": 1, "fin": 5}, {"type": "citation", "debut": 8, "fin": 12}, {"type": "citation", "debut": 30, "fin": 33}]
    prolonger(e, 35, 6, 4)
    assert [round(x["fin"], 2) for x in e] == [7.95, 16, 35]
