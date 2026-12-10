"""Genera la web estática en ./site: portada con secciones por país,
una página por país, una por destino y una por oferta."""
import hashlib
import json
import re
import shutil
import unicodedata
from datetime import date, datetime, timezone

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import SITE_DIR, STATIC_DIR, TEMPLATES_DIR
from . import aerolineas, clima, countrypage, explorer, extras, feriados, fx, geo, guias, hubs, requisitos, visas, ogimage, routes, telegram, temporada, whatsapp
from .fetch import with_subid
from .verify import web_visible
from .copywriter import fmt_date, fmt_stops, savings_pct

PER_COUNTRY_HOME = 6
INFO_PAGES = {"como-verificamos": "Cómo verificamos los precios",
              "quienes-somos": "Quiénes somos",
              "privacidad": "Política de privacidad",
              "reclamar-vuelo-retrasado": "Vuelo retrasado o cancelado: cuánto te pueden pagar y cómo reclamar"}


def card_image(url: str) -> tuple[str, str]:
    """Foto al tamaño de la tarjeta (~320x150) y al doble para pantallas retina. Unsplash recorta y comprime."""
    if "images.unsplash.com" not in url:
        return url, ""
    base = url.split("?")[0] + "?auto=format&fit=crop&q=60"
    return f"{base}&w=400&h=190", f"{base}&w=800&h=380"


def banner_image(url: str) -> tuple[str, str]:
    """Foto ancha y baja para encabezados (~720x180 y el doble para retina)."""
    if "images.unsplash.com" not in url:
        return url, ""
    base = url.split("?")[0] + "?auto=format&fit=crop&q=60"
    return f"{base}&w=720&h=180", f"{base}&w=1440&h=360"


def dest_slug(name: str, code: str) -> str:
    """'São Paulo', 'SAO' -> 'sao-paulo-sao' (el código evita choques como San José CR / EE. UU.)."""
    ascii_ = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    words = re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")
    return f"{words}-{code.lower()}" if words else code.lower()


def active_deals(conn, cfg: dict, status: str = "active") -> list[dict]:
    today = date.today().isoformat()
    rows = conn.execute(
        """SELECT * FROM deals
           WHERE COALESCE(status, 'active') = ?
             AND published_at >= datetime('now', ?) AND substr(departure_at, 1, 10) >= ?
           ORDER BY score ASC""",
        (status, f"-{cfg['deals']['show_days']} days", today),
    ).fetchall()
    now = datetime.now(timezone.utc)
    if status == "active" and cfg.get("verify"):
        rows = [r for r in rows if web_visible(dict(r), cfg, now)]  # solo verificadas en vivo
    seen, out = set(), []
    for r in rows:  # una oferta por ruta: la mejor
        key = (r["origin"], r["destination"])
        if key in seen:
            continue
        seen.add(key)
        d = dict(r)
        d["ahorro"] = savings_pct(d)
        d["dest_slug"] = dest_slug(d["dest_name"], d["destination"])
        d["img"], d["img2x"] = card_image((cfg.get("dest_images") or {}).get(d["destination"], ""))
        d["tone"] = sum(map(ord, d["destination"] or "")) % 6  # degradado fijo por destino si no hay foto
        out.append(d)
    return out


_VOLATILE = re.compile(r"<time[^>]*>.*?</time>|\?v=[0-9a-f]{6,}|hace \d+ (?:min|h)\b", re.S)


def content_hash(html: str) -> str:
    """Huella del contenido sin lo que cambia en cada corrida (hora de actualización, versiones)."""
    return hashlib.sha1(_VOLATILE.sub("", html).encode()).hexdigest()[:16]


def page_changes(conn, page_hash: dict) -> dict:
    """{URL: 'AAAA-MM-DD' del último cambio real}. Guarda las huellas en el historial."""
    conn.execute("CREATE TABLE IF NOT EXISTS page_mod (path TEXT PRIMARY KEY, hash TEXT, changed TEXT)")
    today = date.today().isoformat()
    old = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT path, hash, changed FROM page_mod")}
    rows = []
    for path, h in page_hash.items():
        prev = old.get(path)
        rows.append((path, h, prev[1] if prev and prev[0] == h else today))
    conn.executemany("INSERT INTO page_mod VALUES (?, ?, ?) ON CONFLICT(path) DO UPDATE SET "
                     "hash = excluded.hash, changed = excluded.changed", rows)
    conn.commit()
    return {p: c for p, _, c in rows}


def sticky(conn, kind: str, key: str, ok: bool) -> bool:
    """Una vez indexable, se queda indexable: evita que una página entre y salga del índice
    (y del sitemap) cada vez que sus datos rozan el umbral."""
    conn.execute("CREATE TABLE IF NOT EXISTS index_sticky (kind TEXT, key TEXT, PRIMARY KEY (kind, key))")
    if ok:
        conn.execute("INSERT OR IGNORE INTO index_sticky VALUES (?, ?)", (kind, key))
        return True
    return conn.execute("SELECT 1 FROM index_sticky WHERE kind = ? AND key = ?", (kind, key)).fetchone() is not None


def stub_missing(conn, page_hash: dict, domain: str) -> int:
    """Páginas que existieron y hoy no se generan: página mínima que manda a su sección, nunca un 404."""
    n = 0
    for (path,) in conn.execute("SELECT path FROM page_mod"):
        if path in page_hash or path == "/" or path.startswith("/oferta/") or not path.startswith("/"):
            continue
        f = SITE_DIR / (path.lstrip("/") + ".html")
        if f.exists():
            continue
        target = path.rsplit("/", 1)[0] or "/"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text('<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
                     '<meta name="robots" content="noindex, follow">'
                     f'<link rel="canonical" href="https://{domain}{target}"><meta http-equiv="refresh" content="0; url={target}">'
                     f'<title>Página movida</title></head><body><p><a href="{target}">Ir a la página</a>.</p></body></html>',
                     encoding="utf-8")
        n += 1
    return n


def build(conn, cfg: dict, ref=None) -> int:
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR),
                      autoescape=select_autoescape(["html"]))
    env.filters["fecha"] = fmt_date
    env.filters["escalas"] = fmt_stops
    env.filters["hace"] = telegram.ago
    env.filters["mes"] = lambda ym: explorer.month_short(ym) if ym else ""

    def fit_title(t: str) -> str:
        """Título de ≤70 caracteres (Bing marca error si es más largo): quita la marca si no cabe."""
        t = " ".join(t.split())
        brand = f" | {cfg['site']['title']}"
        if len(t) > 70 and t.endswith(brand):
            t = t[: -len(brand)]
        return t
    env.filters["fit_title"] = fit_title
    env.filters["subid"] = with_subid  # {{ link|subid("web_oferta") }}: SubID de Travelpayouts por fuente
    photos = cfg.get("dest_images") or {}
    env.globals["dest_banner"] = lambda code: (*banner_image(photos.get(code, "")),
                                               sum(map(ord, code or "")) % 6)  # (foto, foto 2x, degradado)
    env.filters["faq_ld"] = lambda qa: {"@type": "Question", "name": qa[0],
                                        "acceptedAnswer": {"@type": "Answer", "text": qa[1]}}

    deals = active_deals(conn, cfg)
    ended = active_deals(conn, cfg, status="expired")  # sus páginas siguen (con aviso), fuera de listas
    channels = telegram.channel_links(cfg)
    channel_labels = telegram.channel_labels(cfg)
    wa = whatsapp.wa_links(cfg)  # {país: canal de WhatsApp de su región}
    countries = []
    for cid, c in cfg["countries"].items():
        countries.append({"id": cid, "name": c["name"], "flag": c["flag"], "cc": c["cc"], "origins": c["origins"],
                          "term": c.get("term"),
                          "deals": [d for d in deals if d["country"] == cid]})

    # Páginas permanentes por ruta (SEO)
    seo = cfg.get("seo", {})
    route_pages = routes.build_pages(conn, cfg, deals, ended, seo.get("route_min_days", 3),
                                     seo.get("index_min_days", 14), seo.get("index_min_months", 2))
    routes.limit_indexable(conn, route_pages, routes.index_cap(seo))
    slug_of_route = {(r["origin"], r["destination"]): r["slug"] for r in route_pages}
    for d in deals + ended:
        d["route_slug"] = slug_of_route.get((d["origin"], d["destination"]))
    for c in countries:
        c["routes"] = [r for r in route_pages if r["country"] == c["id"]]

    # Servicios complementarios (eSIM, tours, autos) por destino; requieren datos de referencia
    extra = extras.prepare(conn, cfg, ref, sorted({x["destination"] for x in deals + route_pages})) if ref else {}
    claim_link = extras.claim_link(conn, cfg, ref) if ref else ""
    eur_usd = fx.eur_usd(cfg)

    # Páginas permanentes por ciudad de origen y por destino
    origins, dest_hubs = hubs.build(conn, cfg, deals, route_pages, dest_slug)
    origin_by_code = {o["code"]: o for o in origins}
    origin_country = {o["code"]: o["country"] for o in origins}
    for c in countries:
        c["cities"] = [o for o in origins if o["country"] == c["id"]]
        countrypage.summarize(c)  # destinos más baratos, mes más barato, preguntas frecuentes
    for d in deals + ended:
        o = origin_by_code.get(d["origin"])
        d["origin_slug"] = o["slug"] if o else None

    if SITE_DIR.exists():
        shutil.rmtree(SITE_DIR)
    (SITE_DIR / "oferta").mkdir(parents=True)
    (SITE_DIR / "pais").mkdir()
    (SITE_DIR / "destino").mkdir()
    (SITE_DIR / "vuelos").mkdir()
    (SITE_DIR / "desde").mkdir()
    (SITE_DIR / "og").mkdir()
    if STATIC_DIR.exists():
        shutil.copytree(STATIC_DIR, SITE_DIR / "static")
        if (STATIC_DIR / "favicon.ico").exists():  # los navegadores lo piden en la raíz
            shutil.copy(STATIC_DIR / "favicon.ico", SITE_DIR / "favicon.ico")

    # Perfiles oficiales de la marca (sameAs en los datos estructurados de la portada):
    # Threads, canal general de Telegram, canales de WhatsApp y los de social.profiles.
    social = cfg.get("social", {})
    same_as = [(social.get(k) or {}).get("url", "") for k in ("facebook", "instagram", "threads")] + [channels.get("main", "")]
    same_as += [w["url"] for w in wa.values() if w.get("url")] + list(social.get("profiles") or [])
    same_as = [u for u in dict.fromkeys(same_as) if u.startswith("http")]

    css = STATIC_DIR / "style.css"
    asset_v = hashlib.sha1(css.read_bytes()).hexdigest()[:8] if css.exists() else "1"
    guias_pub = guias.published(cfg)
    ctx = {"site": cfg["site"], "asset_v": asset_v, "countries": countries, "total": len(deals),
           "guias_pub": guias_pub,
           "per_home": PER_COUNTRY_HOME,
           "origin_names": cfg.get("origin_names", {}),
           "geo_countries": {cid: {"cc": c["cc"], "tz": cfg.get("timezones", {}).get(cid, []),
                                   "name": c["name"], "flag": c["flag"], "origins": c["origins"],
                                   "tg": channels.get(cid, ""), "wa": (wa.get(cid) or {}).get("url", "")}
                             for cid, c in cfg["countries"].items()},
           "alerts_api": cfg.get("alerts", {}).get("api_base", ""),
           "bot_username": telegram.bot_username(),
           "channels": channels, "channel_labels": channel_labels, "wa_links": wa,
           "threads_url": (cfg.get("social", {}).get("threads") or {}).get("url", ""),
           "same_as": same_as,
           "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
           "updated_iso": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "origins": origins, "og": "/og/inicio.jpg", "extras": extra,
           "home_faq": countrypage.home_faq(countries, deals), "claim_link": claim_link,
           "eur_usd": eur_usd, "usd": lambda eur: fx.usd(eur, eur_usd)}
    by_id = {c["id"]: c for c in countries}

    page_hash = {}  # URL → huella del contenido (para el lastmod real del sitemap)

    def write(path, template, **kw):
        # Cloudflare Pages sirve /x/y.html en /x/y (y redirige la versión con .html): usamos esa URL
        page = "/" if path == "index.html" else "/" + path.removesuffix(".html")
        html = env.get_template(template).render({**ctx, "page_path": page, **kw})
        (SITE_DIR / path).write_text(html, encoding="utf-8")
        page_hash[page] = content_hash(html)

    def og(name, fn, *args, **kw):
        """Genera la imagen para compartir; si algo falla, la página usa la general."""
        try:
            fn(*args, SITE_DIR / "og" / f"{name}.jpg", **kw)
            return f"/og/{name}.jpg"
        except Exception as e:  # noqa: BLE001 — una imagen nunca debe tumbar la corrida
            print(f"  ⚠ imagen {name}: {e}")
            return "/og/inicio.jpg"

    og("inicio", ogimage.page_image, "Vuelos baratos desde Latinoamérica",
       "Ofertas de ida y vuelta muy por debajo de su precio normal", tone=1)

    write("index.html", "index.html")
    write("alertas.html", "alertas.html", og=og("alertas", ogimage.page_image, "Alertas de vuelos baratos",
                                                 "Te avisamos por correo o Telegram cuando baje tu ruta", tone=2))
    for c in countries:
        img = og(f"pais-{c['id']}", ogimage.page_image, f"Vuelos baratos desde {c['name']}",
                 f"{len(c['deals'])} ofertas verificadas ahora" if c["deals"] else "Ofertas de ida y vuelta verificadas",
                 cc=c["cc"], tone=sum(map(ord, c["id"])) % 6)
        write(f"pais/{c['id']}.html", "country.html", c=c, og=img)
    for o in origins:
        sub = (f"{o['n_dests']} destinos internacionales · desde ${o['cheapest']['last_price']:.0f}"
               if o["cheapest"] else "Destinos internacionales de ida y vuelta")
        o["og"] = og(f"desde-{o['slug']}", ogimage.page_image, f"Vuelos baratos desde {o['name']}", sub,
                     cc=o["cc"], kicker=o["country_name"], tone=sum(map(ord, o["code"])) % 6)
        write(f"desde/{o['slug']}.html", "origin.html", o=o, c=by_id.get(o["country"]), og=o["og"])
    destinations = {}
    for h in dest_hubs:
        destinations[h["dest_slug"]] = h
        h["og"] = og(f"destino-{h['dest_slug']}", ogimage.page_image, f"Vuelos baratos a {h['dest_name']}",
                     ("Ofertas de ida y vuelta verificadas" if h.get("stale") else f"Desde ${h['low']:.0f} ida y vuelta")
                     + (f" · {h['dest_country']}" if h["dest_country"] else ""),
                     tone=h["tone"])
        # Indexable solo con datos de varias ciudades (≥5) o una oferta y ≥3 ciudades; el resto, noindex
        h["indexable"] = not h.get("stale") and sticky(conn, "destino", h["dest_slug"],
                                                       len(h["origins"]) >= 5 or bool(h["deals"]) and len(h["origins"]) >= 3)
        write(f"destino/{h['dest_slug']}.html", "destination.html", dest=h, deals=h["deals"], og=h["og"],
              noindex=not h["indexable"])
    for d in deals + ended:
        img = og(f"oferta-{d['slug']}", ogimage.deal_image, d, (by_id.get(d["country"]) or {}).get("cc", ""))
        if d in deals:  # versión vertical para redes (Threads); no la usa la página
            cc = (by_id.get(d["country"]) or {}).get("cc", "")
            photo = ogimage.fetch_photo(ogimage.photo_url((cfg.get("dest_images") or {}).get(d["destination"], "")))
            og(f"social-{d['slug']}", ogimage.social_image, d, cc, photo=photo)
        # Las ofertas duran horas o días (luego redirigen a su ruta): son para redes y alertas, no para Google
        write(f"oferta/{d['slug']}.html", "deal.html", d=d, c=by_id.get(d["country"]), dest_pages=destinations, og=img,
              noindex=True)
    # Datos del explorador y de visas (las páginas de ruta enlazan a "¿Necesitas visa?")
    xp_rows = explorer.items(conn, cfg, origins, route_pages, deals, dest_slug,
                             lambda code: card_image(photos.get(code, ""))[0], set(destinations))
    conn.execute("CREATE TABLE IF NOT EXISTS visa_pages (country TEXT, dest TEXT, name TEXT, PRIMARY KEY (country, dest))")
    vi_known = {}
    for r in conn.execute("SELECT country, dest, name FROM visa_pages"):
        vi_known.setdefault(r[0], {})[r[1]] = r[2]
    vi_passports, vi_pairs, vi_date = visas.build(cfg, xp_rows, origins, vi_known)
    conn.executemany("INSERT OR IGNORE INTO visa_pages VALUES (?, ?, ?)",
                     [(v["cid"], v["dest"], v["dname"]) for v in vi_pairs])
    conn.commit()
    visa_of = {(v["pp"]["id"], v["dest"]): v for v in vi_pairs}
    visa_by_route = {(r["o"], r["d"]): visa_of.get((origin_country.get(r["o"]), r["cc"].upper()))
                     for r in xp_rows if r["cc"]}
    # Bandera (ISO en minúsculas) de cada aeropuerto: destinos por el explorador, orígenes por su país
    flag_of = {x["d"]: x["cc"] for x in xp_rows if x["cc"]}
    flag_of.update({code: (cfg["countries"].get(cid) or {}).get("cc", "").lower()
                    for code, cid in origin_country.items()})
    for r in route_pages:
        o = origin_by_code.get(r["origin"])
        dh = destinations.get(dest_slug(r["dest_name"], r["destination"]))
        r["origin_slug"] = o["slug"] if o else None
        r["dest_slug"] = dh["dest_slug"] if dh else None
        write(f"vuelos/{r['slug']}.html", "route.html", r=r, c=by_id.get(r["country"]), faqs=routes.faq(r), flag_of=flag_of,
              visa=visa_by_route.get((r["origin"], r["destination"])),
              noindex=not r["indexable"],
              og=(r["deal"] and f"/og/oferta-{r['deal']['slug']}.jpg") or (dh or {}).get("og") or (o or {}).get("og", ctx["og"]))
    # Explorador por presupuesto: herramienta general + una página por ciudad de salida
    xp_pages = explorer.origin_pages(xp_rows, origins)
    explorer.write_json(xp_rows, SITE_DIR / "data" / "explorar.json")
    xp_ctx = {"regions": geo.REGIONS, "months": explorer.month_options(xp_rows), "xp_pages": xp_pages,
              "xp_version": hashlib.sha1(json.dumps(xp_rows).encode()).hexdigest()[:8]}
    write("a-donde-volar.html", "explorer.html", **xp_ctx,
          og=og("a-donde-volar", ogimage.page_image, "¿A dónde puedes volar con $300?",
                "Elige tu ciudad y tu presupuesto: todos los destinos que caben", tone=2,
                kicker="Explorador de vuelos baratos"))
    (SITE_DIR / "a-donde-volar").mkdir(exist_ok=True)
    for xp in xp_pages:
        if not xp["n"]:
            continue
        img = og(f"xp-{xp['slug']}", ogimage.page_image, f"¿A dónde viajar desde {xp['name']}?",
                 f"{xp['under500']} destinos por menos de $500 ida y vuelta · desde ${xp['cheapest']['p']}",
                 cc=xp["cc"], tone=sum(map(ord, xp["code"])) % 6, kicker="Explorador por presupuesto")
        write(f"a-donde-volar/desde-{xp['slug']}.html", "explorer.html", p=xp, noindex=not xp["indexable"],
              og=img, **xp_ctx)

    # Feriados y puentes por país: el año en curso (y el siguiente desde octubre)
    today_d = date.today()
    fe_years = [today_d.year] + ([today_d.year + 1] if today_d.month >= 10 else [])
    fe_year = fe_years[-1]
    (SITE_DIR / "feriados").mkdir(exist_ok=True)
    fe_all = {}
    for y in fe_years:
        fe_all[y] = feriados.build(cfg, xp_rows, origins, y, today_d)
        for f in fe_all[y]:
            img = og(f"feriados-{f['slug']}", ogimage.page_image, f"Feriados {y} en {f['name']}",
                     f"{len(f['long_free'])} fines de semana largos y los mejores puentes del año",
                     cc=f["cc"], tone=sum(map(ord, f["id"])) % 6, kicker="Feriados y puentes")
            write(f"feriados/{f['slug']}.html", "feriados_pais.html", f=f, fe_pages=fe_all[y], og=img)
    fe_pages = fe_all[fe_year]
    write("feriados.html", "feriados.html", fe_pages=fe_pages, fe_year=fe_year,
          og=og("feriados", ogimage.page_image, f"Feriados {fe_year} en Latinoamérica",
                "Fines de semana largos, puentes y vuelos baratos por país", tone=0, kicker="Planifica tus viajes"))

    # ¿Necesito visa? por pasaporte y por pasaporte + destino (solo destinos con vuelos)
    vi_ctx = {"vi_passports": vi_passports, "vi_updated": visas.fmt_date(vi_date),
              "vi_reviewed": visas.fmt_date(requisitos.REVIEWED)}
    write("visas.html", "visas.html", **vi_ctx,
          og=og("visas", ogimage.page_image, "¿Necesito visa?",
                "A qué países puedes viajar sin visa con tu pasaporte", tone=3, kicker="Requisitos de viaje"))
    for vp in vi_passports:
        (SITE_DIR / "visas" / vp["slug"]).mkdir(parents=True, exist_ok=True)
        vp["og"] = og(f"visas-{vp['slug']}", ogimage.page_image, f"¿A dónde pueden viajar los {vp['demonym']} sin visa?",
                      f"{vp['easy']} países sin visa o con visa al llegar", cc=vp["cc"], tone=3,
                      kicker="Requisitos de viaje")
        write(f"visas/{vp['slug']}.html", "visas_pasaporte.html", p=vp, og=vp["og"], **vi_ctx)

    # ¿Cuándo viajar? Mejor época por precio y clima (por destino y por mes)
    clima.ensure(conn, ref, [x["d"] for x in sorted(xp_rows, key=lambda x: x["p"]) if x["ds"]])
    cv_pages = temporada.build(xp_rows, clima.load(conn), cfg.get("origin_names", {}), today_d)
    for t in cv_pages:
        t["indexable"] = sticky(conn, "cuando", t["url"], t["indexable"])
    cv_months = temporada.month_pages(cv_pages, today_d)
    cv_ctx = {"cv_months": cv_months}
    (SITE_DIR / "cuando-viajar").mkdir(exist_ok=True)
    visas_by_dest = {}
    for v in vi_pairs:
        visas_by_dest.setdefault(v["dest"], []).append(
            {"url": v["url"], "cc": v["pp"]["cc"], "name": v["pp"]["name"], "key": v["visa"]["key"]})
    for t in cv_pages:
        dh = destinations.get(t["slug"]) or {}
        related = [x for x in cv_pages if x["region"] == t["region"] and x is not t and x["indexable"]][:14]
        write(f"cuando-viajar/{t['slug']}.html", "cuando_destino.html", t=t, ch=temporada.chart(t),
              visas=visas_by_dest.get((t["cc"] or "").upper(), []), related=related,
              noindex=not t["indexable"], og=dh.get("og") or ctx["og"], **cv_ctx)
    for mp in cv_months:
        img = og(f"cuando-{mp['slug']}", ogimage.page_image, f"¿A dónde viajar en {mp['name']}?",
                 "Destinos baratos y con buen clima ese mes", tone=mp["mi"] % 6, kicker="Mejor época para viajar")
        write(f"cuando-viajar/{mp['slug']}.html", "cuando_mes.html", mp=mp, og=img, **cv_ctx)
    write("cuando-viajar.html", "cuando.html", cv_pages=cv_pages, cv_regions=temporada.regions(cv_pages),
          cv_top=[t for t in cv_pages if t["indexable"]][:9], cv_now=today_d.month - 1,
          og=og("cuando-viajar", ogimage.page_image, "¿Cuándo es más barato viajar?",
                "El mes más barato y el clima de cada destino", tone=5, kicker="Mejor época para viajar"), **cv_ctx)

    # Requisitos para viajar por país de destino (visa por pasaporte, formularios, seguro, salud)
    rq_pages = requisitos.build(xp_rows, vi_passports, vi_pairs, cfg)
    rq_ctx = {"rq_pages": rq_pages, "rq_reviewed": visas.fmt_date(requisitos.REVIEWED),
              "rq_year": requisitos.REVIEWED[:4], "rq_vi_updated": visas.fmt_date(vi_date)}
    (SITE_DIR / "requisitos").mkdir(exist_ok=True)
    cv_slugs = {t["slug"] for t in cv_pages}
    for q in rq_pages:
        img = og(f"requisitos-{q['slug']}", ogimage.page_image, f"Requisitos para viajar a {q['name']}",
                 "Visa según tu pasaporte, formularios, seguro y vacunas", cc=q["cc"].lower(), tone=3,
                 kicker="Requisitos de viaje")
        write(f"requisitos/{q['slug']}.html", "requisitos_pais.html", q=q, og=img, cv_slugs=cv_slugs,
              noindex=not q["indexable"], **rq_ctx)
    write("requisitos.html", "requisitos.html", **rq_ctx,
          og=og("requisitos", ogimage.page_image, "Requisitos para viajar", "Visa, formularios, seguro y vacunas por país",
                tone=3, kicker="Requisitos de viaje"))
    rq_by_cc = {q["cc"]: q for q in rq_pages}
    for vx in vi_pairs:  # las páginas de visa enlazan a los requisitos completos del país
        write(f"visas/{vx['pp']['slug']}/{vx['dslug']}.html", "visas_destino.html", x=vx, og=vx["pp"]["og"],
              rq_by_cc=rq_by_cc, noindex=not vx["indexable"], **vi_ctx)

    # Equipaje y tarifas por aerolínea + verificador "¿Cabe mi equipaje?"
    eq_airlines = aerolineas.build(route_pages)
    eq_json = []
    for a in eq_airlines:
        free_from = next((f[0] for f in a["fares"] if f[2]), "")
        eq_json.append({"s": a["slug"], "n": a["name"], "cc": a["cc"], "p": a["personal"]["dims"],
                        "pk": a["personal"]["kg"], "c": a["carry"]["dims"], "ck": a["carry"]["kg"],
                        "cfree": bool(a["cheapest"][2]), "cfrom": free_from})
    eq_ctx = {"eq_airlines": eq_airlines, "eq_reviewed": visas.fmt_date(aerolineas.REVIEWED),
              "eq_gone": aerolineas.GONE, "eq_year": aerolineas.REVIEWED[:4]}
    write("equipaje.html", "equipaje.html", eq_json=eq_json, **eq_ctx,
          eq_free=[a["name"] for a in eq_airlines if a["cheapest"][2]],
          og=og("equipaje", ogimage.page_image, "¿Cabe mi equipaje?",
                f"Medidas y tarifas de {len(eq_airlines)} aerolíneas comparadas", tone=4,
                kicker="Equipaje y tarifas"))
    (SITE_DIR / "equipaje").mkdir(exist_ok=True)
    for a in eq_airlines:
        img = og(f"equipaje-{a['slug']}", ogimage.page_image, f"Equipaje en {a['name']}",
                 "Medidas, peso y qué incluye cada tarifa", tone=4, kicker="Equipaje y tarifas")
        write(f"equipaje/{a['slug']}.html", "equipaje_aerolinea.html", a=a, og=img, **eq_ctx)

    # Guías: se publican solas cuando llega su fecha (config guias.<slug>.publish_on)
    (SITE_DIR / "guias").mkdir(exist_ok=True)
    photo_by_cc = {}
    for r in xp_rows:
        if r.get("img") and r.get("cc"):
            photo_by_cc.setdefault(r["cc"].lower(), r["img"])
    gctx = {"g_visas": guias.visa_guide(vi_passports, vi_pairs, photo_by_cc=photo_by_cc),
            "g_cheap": guias.cheap_guide(route_pages),
            "g_fares": guias.fares_guide(), "vi_updated": visas.fmt_date(vi_date),
            "vi_reviewed": visas.fmt_date(requisitos.REVIEWED), "eq_reviewed": visas.fmt_date(aerolineas.REVIEWED),
            "fmt_date_es": visas.fmt_date}
    for g in guias_pub:
        img = og(f"guia-{g['slug']}", ogimage.page_image, g["og_title"], g["og_sub"], tone=g.get("tone", 2),
                 kicker="Guía")
        write(f"guias/{g['slug']}.html", g["template"], g=g, title=g["title"], og=img, **gctx)
    write("guias.html", "guias.html", title="Guías para viajar barato desde Latinoamérica")

    for page, title in INFO_PAGES.items():
        write(f"{page}.html", f"{page}.html", title=title)
    write("404.html", "404.html", page_path=None)

    # Ofertas que ya no tienen página: su URL redirige (301) a la página de la ruta o del país.
    # Cloudflare Pages lee como máximo 2.000 reglas de _redirects: las más nuevas van ahí y,
    # para que ninguna dé 404 (ya pasó al superar el tope), cada oferta vieja deja además una
    # página mínima que manda al visitante a su ruta (noindex + canonical + meta refresh).
    live = {d["slug"] for d in deals + ended}
    redirects, stubs = [], []
    for x in conn.execute(
            """SELECT slug, origin, destination, country FROM deals
               WHERE published_at >= datetime('now', ?) ORDER BY published_at DESC""",
            (f"-{seo.get('stub_days', 365)} days",)).fetchall():
        if x["slug"] in live:
            continue
        rs = slug_of_route.get((x["origin"], x["destination"]))
        target = f"/vuelos/{rs}" if rs else f"/pais/{x['country']}"
        redirects.append(f"/oferta/{x['slug']} {target} 301")
        stubs.append((x["slug"], target))
    for slug, target in stubs:
        (SITE_DIR / "oferta" / f"{slug}.html").write_text(
            '<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
            '<meta name="robots" content="noindex, follow">'
            f'<link rel="canonical" href="https://{cfg["site"]["domain"]}{target}"><meta http-equiv="refresh" content="0; url={target}">'
            f'<title>Oferta terminada</title></head><body><p>Esta oferta terminó. '
            f'<a href="{target}">Ver precios actuales de la ruta</a>.</p></body></html>', encoding="utf-8")
    for f in fe_all[fe_years[0]]:  # feriados del año anterior: a la página del año actual
        redirects.insert(0, f"/feriados/{f['id']}-{fe_years[0] - 1} /feriados/{f['slug']} 301")
    for src, dst in (seo.get("legacy_redirects") or {}).items():
        f = SITE_DIR / (src.strip("/") + ".html")
        if src.strip("/") and not f.exists() and not (SITE_DIR / src.strip("/") / "index.html").exists():
            redirects.insert(0, f"{src} {dst} 301")
    redirects = redirects[:1900]
    (SITE_DIR / "_redirects").write_text("\n".join(redirects) + ("\n" if redirects else ""))

    # Sitemap: solo páginas permanentes e indexables. Las /oferta/ duran horas o días
    # (gastarían rastreo); Google las descubre igual por los enlaces internos.
    base = f"https://{cfg['site']['domain']}"
    today = date.today().isoformat()
    urls = ([(f"{base}/", today), (f"{base}/alertas", None)] + [(f"{base}/{p}", None) for p in INFO_PAGES]
            + [(f"{base}/guias", None)] + [(f"{base}{g['url']}", None) for g in guias_pub]
            + [(f"{base}/pais/{c['id']}", today) for c in countries]
            + [(f"{base}/desde/{o['slug']}", today) for o in origins]
            + [(f"{base}/destino/{s}", today) for s, h in destinations.items() if h["indexable"]]
            + [(f"{base}/a-donde-volar", today)]
            + [(f"{base}/feriados", today)]
            + [(f"{base}/requisitos", today)] + [(f"{base}{q['url']}", today) for q in rq_pages if q["indexable"]]
            + [(f"{base}/cuando-viajar", today)] + [(f"{base}/cuando-viajar/{m['slug']}", today) for m in cv_months]
            + [(f"{base}{t['url']}", today) for t in cv_pages if t["indexable"]]
            + [(f"{base}/equipaje", today)] + [(f"{base}/equipaje/{a['slug']}", today) for a in eq_airlines]
            + [(f"{base}/visas", today)] + [(f"{base}/visas/{v['slug']}", today) for v in vi_passports]
            + [(f"{base}{v['url']}", today) for v in vi_pairs if v["indexable"]]
            + [(f"{base}/feriados/{f['slug']}", today) for y in fe_years for f in fe_all[y]]
            + [(f"{base}/a-donde-volar/desde-{x['slug']}", today) for x in xp_pages if x["n"] and x["indexable"]]
            + [(f"{base}/vuelos/{r['slug']}", r["lastmod"]) for r in route_pages if r["indexable"]])
    # lastmod = día en que el contenido de la página cambió de verdad (no "hoy" en cada corrida:
    # Google deja de creerle al sitemap si todas las fechas cambian siempre)
    changed = page_changes(conn, page_hash)
    stub_missing(conn, page_hash, cfg["site"]["domain"])
    urls = [(u, changed.get(u.removeprefix(base) or "/") or m) for u, m in urls]
    (SITE_DIR / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"  <url><loc>{u}</loc>" + (f"<lastmod>{m}</lastmod>" if m else "") + "</url>\n"
                  for u, m in urls) + "</urlset>\n")
    n_idx = sum(r["indexable"] for r in route_pages)
    print(f"[web] rutas: {len(route_pages)} páginas, {n_idx} indexables, {len(route_pages) - n_idx} con noindex")
    (SITE_DIR / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {base}/sitemap.xml\n")
    return len(deals)
