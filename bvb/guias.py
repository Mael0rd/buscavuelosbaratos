"""Guías escritas a mano (/guias y /guias/<slug>), con datos reales del propio sitio.

Cada guía tiene fecha de publicación en config.yaml (`guias:`): la corrida de cada hora la
publica sola cuando llega su fecha. Antes de esa fecha no se genera la página, no sale en
/guias, ni en el pie ni en el sitemap. Así se publica una por semana sin tocar nada.
"""
import statistics
from datetime import date

from . import aerolineas, geo

AMERICAS = ("norteamerica", "centroamerica", "caribe", "sudamerica")
EASY = ("free", "arrival", "eta", "evisa")


def published(cfg: dict, today: date | None = None) -> list[dict]:
    """Guías con fecha de publicación cumplida, de la más nueva a la más vieja."""
    today = today or date.today()
    out = []
    for slug, g in (cfg.get("guias") or {}).items():
        day = g.get("publish_on")
        day = day if isinstance(day, date) else date.fromisoformat(str(day))
        if day <= today:
            out.append({**g, "slug": slug, "url": f"/guias/{slug}", "publish_on": day})
    return sorted(out, key=lambda g: g["publish_on"], reverse=True)


# ---------- Visas para cubanos y venezolanos ----------
def visa_guide(passports: list[dict], pairs: list[dict], ids=("cuba", "venezuela"),
               photo_by_cc: dict | None = None) -> list[dict]:
    """Por pasaporte: destinos de América por tipo de trámite (con precio y enlace si lo hay),
    y cuántos destinos fáciles hay fuera de América."""
    page_of = {(x["pp"]["id"], x["dest"].lower()): x for x in pairs}
    out = []
    for p in passports:
        if p["id"] not in ids:
            continue
        groups = {k: [] for k in EASY}
        visa_needed, outside = [], {k: 0 for k in EASY}
        for i in p["items"]:
            region = geo.region(i["name"])
            if region not in AMERICAS:
                if i["key"] in EASY:
                    outside[i["key"]] += 1
                continue
            pair = page_of.get((p["id"], i["cc"]))
            row = {**i, "region": geo.REGIONS[region], "url": pair["url"] if pair else None,
                   "official": pair["official"] if pair else None,
                   "img": (photo_by_cc or {}).get(i["cc"]) or ""}
            if i["key"] in EASY:
                groups[i["key"]].append(row)
            elif i["key"] == "visa":
                visa_needed.append(row)
        for k in groups:
            groups[k].sort(key=lambda r: (r["from"] is None, r["from"] or 0, r["name"]))
        out.append({"p": p, "groups": groups, "visa_needed": sorted(visa_needed, key=lambda r: r["name"]),
                    "outside": outside, "n_americas": sum(len(v) for v in groups.values())})
    order = {cid: n for n, cid in enumerate(ids)}
    return sorted(out, key=lambda g: order[g["p"]["id"]])


# ---------- Cómo saber si un vuelo es barato ----------
def cheap_guide(route_pages: list[dict], n: int = 4) -> dict:
    """Ejemplos reales: rutas con más historial (una por país), con precio típico, el más bajo
    visto, el de hoy y la diferencia entre el mes más barato y el más caro."""
    rich = [r for r in route_pages if r["days"] >= 14 and len(r["months"]) >= 3]
    rich.sort(key=lambda r: (-r["days"], -len(r["months"]), r["slug"]))
    examples, seen = [], set()
    for r in rich:
        if r["country"] in seen:
            continue
        seen.add(r["country"])
        prices = [p for _, p in r["months"]]
        today_p = r["points"][-1][1]
        hi = max(max(prices), today_p, r["typical"])
        lo = min(min(prices), r["low"], today_p)
        span = (hi - lo) or 1
        pos = lambda v: round((v - lo) / span * 100, 1)  # noqa: E731 — posición en la barra (0–100 %)
        m_lo = min(prices)
        examples.append({
            "gauge": {"lo": round(lo), "hi": round(hi), "low": pos(r["low"]), "typical": pos(r["typical"]),
                      "today": pos(today_p), "deal": pos(r["typical"] * 0.9)},
            "bars": [{"m": m, "p": round(p), "h": round(p / hi * 100), "best": p == m_lo} for m, p in r["months"]],
            "r": r, "typical": round(r["typical"]), "low": round(r["low"]), "today": round(today_p),
            "vs": round((today_p / r["typical"] - 1) * 100),
            "low_vs": round((r["low"] / r["typical"] - 1) * 100),
            "m_min": min(r["months"], key=lambda x: x[1]), "m_max": max(r["months"], key=lambda x: x[1]),
        })
        if len(examples) == n:
            break
    spreads = [max(p for _, p in r["months"]) / min(p for _, p in r["months"]) - 1
               for r in rich if min(p for _, p in r["months"]) > 0]
    return {"examples": examples, "n_routes": len(route_pages),
            "month_spread": round(statistics.median(spreads) * 100) if spreads else None}


# ---------- Tarifas básicas en Latinoamérica ----------
def fares_guide() -> dict:
    """La tarifa más barata de cada aerolínea y qué incluye, agrupadas por lo que dejan llevar."""
    rows = []
    for a in aerolineas.AIRLINES:
        name, personal, carry, checked, note = a["fares"][0]
        d = (a.get("personal") or {}).get("dims")
        rows.append({"a": a, "fare": name, "personal": personal, "carry": carry, "checked": checked, "note": note,
                     "pdims": d, "pvol": round(d[0] * d[1] * d[2] / 1000, 1) if d else None})
    top = max((r["pvol"] for r in rows if r["pvol"]), default=1)
    for r in rows:
        r["pbar"] = round(r["pvol"] / top * 100) if r["pvol"] else None
    return {"rows": rows, "by_size": sorted([r for r in rows if r["pvol"]], key=lambda r: -r["pvol"]),
            "with_carry": [r for r in rows if r["carry"]], "without_carry": [r for r in rows if not r["carry"]],
            "reviewed": aerolineas.REVIEWED}
