from bvb.site import dest_slug


def test_dest_slug():
    assert dest_slug("São Paulo", "SAO") == "sao-paulo-sao"
    assert dest_slug("San José", "SJO") != dest_slug("San José", "SJC")
    assert dest_slug("", "MAD") == "mad"


def test_card_image():
    from bvb.site import card_image
    a, b = card_image("https://images.unsplash.com/photo-1?auto=format&fit=crop&w=800&q=70")
    assert a.endswith("&w=400&h=190") and b.endswith("&w=800&h=380") and a.count("?") == 1
    assert card_image("https://otro.com/x.jpg") == ("https://otro.com/x.jpg", "")
    assert card_image("") == ("", "")


def test_huella_ignora_hora_y_version():
    from bvb import site
    a = '<link href="/s.css?v=abc12345"><time datetime="x">2026-11-30 10:00 UTC</time> hace 3 h <b>$200</b>'
    b = '<link href="/s.css?v=ffff0000"><time datetime="y">2026-11-30 11:00 UTC</time> hace 4 h <b>$200</b>'
    assert site.content_hash(a) == site.content_hash(b)
    assert site.content_hash(a) != site.content_hash(a.replace("$200", "$180"))


def test_indexable_no_parpadea():
    import sqlite3
    from bvb import site
    c = sqlite3.connect(":memory:")
    assert not site.sticky(c, "destino", "lima", False)
    assert site.sticky(c, "destino", "lima", True)
    assert site.sticky(c, "destino", "lima", False)       # ya estuvo abierta: sigue abierta


def test_pagina_que_desaparece_no_da_404(tmp_path, monkeypatch):
    import sqlite3
    from bvb import site
    monkeypatch.setattr(site, "SITE_DIR", tmp_path)
    c = sqlite3.connect(":memory:")
    site.page_changes(c, {"/requisitos/aruba": "a", "/requisitos": "b"})
    assert site.stub_missing(c, {"/requisitos": "b"}, "x.com") == 1
    html = (tmp_path / "requisitos" / "aruba.html").read_text()
    assert "noindex" in html and 'url=/requisitos"' in html


def test_guias_se_publican_en_su_fecha():
    from datetime import date
    from bvb import guias
    cfg = {"guias": {"a": {"publish_on": date(2026, 12, 10)}, "b": {"publish_on": "2026-12-17"},
                     "c": {"publish_on": date(2026, 12, 24)}}}
    assert [g["slug"] for g in guias.published(cfg, date(2026, 12, 9))] == []
    assert [g["slug"] for g in guias.published(cfg, date(2026, 12, 10))] == ["a"]
    assert [g["slug"] for g in guias.published(cfg, date(2026, 12, 20))] == ["b", "a"]
    assert guias.published(cfg, date(2026, 12, 24))[0]["url"] == "/guias/c"
