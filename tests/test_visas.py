from bvb import visas

CFG = {"countries": {"costa-rica": {"name": "Costa Rica", "cc": "CR", "origins": ["SJO"]},
                     "puerto-rico": {"name": "Puerto Rico", "cc": "PR", "origins": ["SJU"]}}}
ORIGINS = [{"code": "SJO", "country": "costa-rica"}, {"code": "SJU", "country": "puerto-rico"}]


def row(o, d, name, ctry, cc, p):
    return {"o": o, "d": d, "n": name, "c": ctry, "cc": cc, "p": p, "r": "x", "rs": None, "ds": d.lower(),
            "img": "", "deal": None, "bm": None, "dir": 0, "km": 1000, "m": {}}


ROWS = [row("SJO", "MAD", "Madrid", "España", "es", 700), row("SJO", "NYC", "Nueva York", "EE. UU.", "us", 400),
        row("SJO", "SJU", "San Juan", "Puerto Rico", "pr", 300), row("SJO", "CUR", "Willemstad", "Curazao", "cw", 500),
        row("SJU", "MIA", "Miami", "EE. UU.", "us", 150), row("SJU", "MAD", "Madrid", "España", "es", 600)]


def test_paginas_por_pasaporte_y_destino(monkeypatch):
    monkeypatch.setattr(visas, "_download", lambda name: None)  # usa la copia del repositorio
    pps, pairs, updated = visas.build(CFG, ROWS, ORIGINS)
    cr = next(p for p in pps if p["passport"] == "CR")
    assert cr["slug"] == "costarricenses" and updated == "2026-02-17"
    by = {(x["pp"]["passport"], x["dest"]): x for x in pairs}
    assert by[("CR", "ES")]["visa"]["key"] == "free" and "ETIAS" in by[("CR", "ES")]["note"]
    assert by[("CR", "US")]["visa"]["key"] == "visa" and "B1/B2" in by[("CR", "US")]["note"]
    assert by[("CR", "PR")]["visa"]["key"] == "visa"          # Puerto Rico: reglas de EE. UU.
    assert ("CR", "CW") not in by                               # sin datos: no se inventa
    assert ("US", "US") not in by and ("US", "ES") in by        # Puerto Rico → EE. UU. es nacional
    assert [x["n"] for x in cr["cheap"]] == ["Madrid"]          # sin visa y con vuelo
    assert by[("CR", "ES")]["url"] == "/visas/costarricenses/espana"


def test_texto_del_estado():
    e = visas.entry({"status": "visa free", "days": 90})
    assert e["key"] == "free" and e["label"] == "No necesitas visa · hasta 90 días"
    assert visas.entry(None)["key"] == "visa"


def test_solo_se_indexan_las_que_dicen_algo_propio(monkeypatch):
    monkeypatch.setattr(visas, "_download", lambda name: None)
    rows = ROWS + [row("SJO", "LIM", "Lima", "Perú", "pe", 450), row("SJO", "BOG", "Bogotá", "Colombia", "co", 300)]
    cfg = {**CFG, "seo": {"visa_keep": ["/visas/costarricenses/colombia"]}}
    _, pairs, _ = visas.build(cfg, rows, ORIGINS)
    by = {(x["pp"]["passport"], x["dest"]): x for x in pairs}
    assert by[("CR", "ES")]["indexable"]                        # nota Schengen + fuente oficial
    assert by[("CR", "PR")]["indexable"] and by[("CR", "PR")]["official"]  # reglas y fuente de EE. UU.
    assert "Estados Unidos" in by[("CR", "PR")]["note"]
    assert not by[("CR", "PE")]["indexable"]                    # solo el dato de la base: noindex
    assert by[("CR", "CO")]["indexable"]                        # ya trajo clics: se mantiene


def test_pagina_que_ya_existio_no_desaparece(monkeypatch):
    monkeypatch.setattr(visas, "_download", lambda name: None)
    rows = [r for r in ROWS if r["d"] != "MAD"]                 # esta semana no hay vuelos a Madrid
    pps, pairs, _ = visas.build(CFG, rows, ORIGINS, {"costa-rica": {"ES": "España"}})
    es = next(x for x in pairs if x["pp"]["passport"] == "CR" and x["dest"] == "ES")
    assert es["flights"] == [] and es["url"] == "/visas/costarricenses/espana"
    cr = next(p for p in pps if p["passport"] == "CR")
    assert next(i for i in cr["items"] if i["cc"] == "es")["has_page"]
