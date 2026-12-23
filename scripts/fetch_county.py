#!/usr/bin/env python3
"""Build data/projects.json from Kitsap County DCD's public permit feeds.

Sources (Kitsap County open data, ArcGIS Online, no key needed):
  - Permit_Activity_DCD_Permits_view: every DCD permit submitted 2020+ (SmartGov),
    geocoded, with jurisdiction (e.g. "Silverdale UGA"), zone, and a Units field.
  - MajorPermitActivity2026_view: the county's curated "major permits" list,
    which adds lot counts and some land-use cases missing from the first feed.

Coverage: unincorporated Kitsap only (Silverdale, Central Kitsap, Kingston,
Port Orchard UGA, etc.). The cities of Bremerton, Poulsbo, Port Orchard and
Bainbridge Island run their own permit systems and are NOT in these feeds.

Usage:  python3 scripts/fetch_county.py            (all unincorporated areas)
        python3 scripts/fetch_county.py --raw-only  (just refresh data/raw)
Stdlib only.
"""
import csv
import json
import os
import math
import re
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "projects.json"
OVERRIDES = ROOT / "data" / "overrides.json"

SVC = "https://services6.arcgis.com/qt3UCV9x5kB4CwRA/arcgis/rest/services"
FEEDS = {
    "dcd": f"{SVC}/Permit_Activity_DCD_Permits_view/FeatureServer/0/query",
    "major": f"{SVC}/MajorPermitActivity2026_view/FeatureServer/0/query",
}

# Building permits that create homes. Units field is trustworthy for these.
HOME_BUILDING_TYPES = {
    "R-SFR": "House", "R-SFR/USING BASIC": "House", "R-SFR/MODULAR HOME": "House",
    "R-SFR & ADU-A": "House + ADU", "MH-LOT": "Manufactured home",
    "R-SFR/TOWNHOME": "Townhomes",
    "R-MULTI-DUPX": "Duplex", "R-MULTI-DUPX/USING BASIC": "Duplex",
    "C-MULTI 3+": "Apartments", "C-MIXED": "Mixed use",
    "R-SFR/ADU": "ADU", "R-SFR/ADU-A": "ADU", "R-SFR/ADU-D": "ADU",
    "R-SFR/ADU-USING BASIC": "ADU", "MH-ADU": "ADU", "R-SFR/ALQ": "ADU",
}
# Commercial types whose Units field is often square footage: parse text instead.
TEXT_UNITS_ONLY = {"C-MIXED"}
# Temporary Certificates of Occupancy: number is the parent permit + "TCO" (e.g. 22-03578TCO).
TCO_TYPES = ["TCO - COM"]
REVIEW_DAYS = 3 * 365  # issued this long ago, never finaled, no activity -> flag for review
# Land-use / site-development steps that come before building permits.
LAND_USE_TYPES = {
    "P PLAT": "Subdivision", "P PLAT AMEND MINOR": "Subdivision", "F PLAT": "Subdivision",
    "P SP": "Short plat", "F SP": "Short plat", "SDAP-SHORT SUB": "Short plat",
    "SDAP-LSUB": "Subdivision", "PBD": "Subdivision", "PBD REVISION MAJOR": "Subdivision",
    "BSP": "Binding site plan",
    # Commercial site work only counts if the description mentions homes.
    "SDAP-COMM": None,
}
ALL_TYPES = sorted(set(HOME_BUILDING_TYPES) | set(LAND_USE_TYPES))

STAGES = [
    # id, label, color (same order = lifecycle order)
    ("applied", "Applied", "#c98a1b"),
    ("approved", "Approved", "#a94418"),
    ("construction", "Under construction", "#5b2f86"),
    ("complete", "Complete", "#0b2545"),
    ("stalled", "Stalled", "#8a847b"),
]
RANK = {"applied": 1, "approved": 2, "construction": 3, "complete": 4}
STALL_DAYS = 730  # applied/approved with no activity for 2 years

UNIT_RX = re.compile(
    r"(\d{1,4})\s*[- ]?\s*(?:new\s+)?(?:residential\s+|multi[- ]?family\s+|single[- ]family\s+|"
    r"affordable\s+|senior\s+|market[- ]rate\s+|attached\s+|detached\s+|living\s+)*"
    r"(units?|apartments?|dwelling units?|dwellings|homes|townhomes?|townhouses?|"
    r"residences|lots|cottages|condos?|condominiums?)\b",
    re.I,
)
NON_HOME_RX = re.compile(r"\b(storage|parking|hotel|motel|rv|mini|stall|office|commercial)\b", re.I)


def fetch(name, url):
    where = "Permit_Type IN (%s)" % ",".join("'%s'" % t.replace("'", "''") for t in ALL_TYPES + TCO_TYPES)
    rows, offset = [], 0
    while True:
        q = urllib.parse.urlencode({
            "where": where, "outFields": "*", "returnGeometry": "false", "f": "json",
            "resultOffset": offset, "resultRecordCount": 2000, "orderByFields": "Permit_Number",
        }).encode()
        with urllib.request.urlopen(urllib.request.Request(url, data=q), timeout=60) as r:
            d = json.load(r)
        if "error" in d:
            raise SystemExit(f"{name}: {d['error']}")
        rows += [f["attributes"] for f in d["features"]]
        if not d.get("exceededTransferLimit"):
            break
        offset += len(d["features"])
    RAW.mkdir(parents=True, exist_ok=True)
    (RAW / f"{name}.json").write_text(json.dumps(rows, indent=1))
    print(f"{name}: {len(rows)} permits", file=sys.stderr)
    return rows


def norm(a):
    """Map the two feeds' slightly different field names onto one shape."""
    g = lambda *ks: next((a[k] for k in ks if a.get(k) not in (None, "")), None)
    return {
        "permit": g("Permit_Number"),
        "type": g("Permit_Type"),
        "typeDesc": g("Permit_Type_Description"),
        "rawStatus": g("Permit_Status"),
        "process": g("Process_State"),
        "desc": (g("Project_Name", "Project_Description") or "").strip(),
        "address": g("Site_Address"),
        "parcel": g("Parcel_No"),
        "submitted": ms(g("Date_Submitted")),
        "approved": ms(g("DateApproved", "Date_Approved")),
        "issued": ms(g("DateIssued", "Date_Issued")),
        "finaled": ms(g("DateFinaled", "Date_Finaled")),
        "area": g("Jurisdiction"),
        "areaKind": g("Jurisdiction_Type"),
        "zone": g("Zone"), "zoneName": g("Zone_description"),
        "unitsField": num(g("Units")), "lots": num(g("Lots_Submitted", "LotsSubmited")),
        "lat": num(g("latitude", "Latitude")), "lng": num(g("longitude", "Longitude")),
        "url": g("SmartGov_link", "SmartGovlink"), "noa": g("NOA"),
        "applicant": g("Applicant"), "value": num(g("Value")),
    }


def ms(v):
    if v is None:
        return None
    if isinstance(v, str):
        return v[:10]
    return datetime.fromtimestamp(v / 1000, timezone.utc).date().isoformat()


def num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def text_units(desc):
    """Largest home count mentioned in a description, e.g. '160 units', '56 dwelling units'."""
    best = None
    for m in UNIT_RX.finditer(desc or ""):
        n = int(m.group(1))
        tail = desc[m.end(): m.end() + 12]
        if n == 0 or n > 2000 or NON_HOME_RX.search(tail):
            continue
        best = max(best or 0, n)
    return best


def permit_units(p):
    t = p["type"]
    if t in HOME_BUILDING_TYPES:
        if t in TEXT_UNITS_ONLY:
            return text_units(p["desc"])
        u = p["unitsField"]
        if t == "C-MULTI 3+":
            return text_units(p["desc"]) or (int(u) if u and 3 <= u <= 400 else None)
        if u and 0 < u < 500:
            return int(u)
        return 2 if "DUPX" in t else 1
    return text_units(p["desc"]) or (int(p["lots"]) if p["lots"] else None)


def permit_stage(p):
    s, proc = (p["rawStatus"] or "").upper(), p["process"]
    land = p["type"] in LAND_USE_TYPES
    if "DENIED" in s or "WITHDRAW" in s or "EXPIRED" in s:
        return "dead"
    if proc in ("Closed", "Finaled"):
        return "approved" if land else "complete"
    if p.get("tco") and not land:
        return "complete"  # occupancy granted, final inspection still open
    if proc == "Issued":
        return "approved" if land else "construction"
    if proc in ("ReadyToIssue", "Approved"):
        return "approved"
    return "applied"


def project_key(p):
    """Permits are grouped by the name before ' - ' (e.g. 'MEADOWDALE APTS')."""
    name = re.split(r"\s+-\s+|\s*:\s+", p["desc"], maxsplit=1)[0].strip().upper()
    name = re.split(r"\b(?:SDAP|SITE DEVELOPMENT|PRELIMINARY|PRELIM|FINAL PLAT|PLAT|SUBDIVISION|"
                    r"DIVISION|DIV|PHASE|PH\d*|BLDG|BUILDING|LOT|UNIT|NEW|LLC)\b", name, maxsplit=1)[0]
    name = re.sub(r"[^A-Z0-9 ]+", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def km(a, b):
    dy = (a["lat"] - b["lat"]) * 111.0
    dx = (a["lng"] - b["lng"]) * 111.0 * math.cos(math.radians(a["lat"]))
    return math.hypot(dx, dy)


def merge_prefix_groups(groups):
    """Join 'ARBORWOOD' with 'ARBORWOOD PULTE' when they sit within 1.5 km."""
    def key(g):
        ks = [project_key(p) for p in g if project_key(p)]
        return min(ks, key=len) if ks and len(g) + 0 else ""
    groups = sorted(groups, key=lambda g: len(key(g)))
    out = []
    for g in groups:
        k = key(g)
        single = len(g) == 1 and HOME_BUILDING_TYPES.get(g[0]["type"]) in ("House", "ADU", "Manufactured home")
        if k and not single:
            for o in out:
                ok = key(o)
                if ok and (k == ok or k.startswith(ok + " ")) and km(o[0], g[0]) < 1.5 and not (
                        len(o) == 1 and HOME_BUILDING_TYPES.get(o[0]["type"]) in ("House", "ADU", "Manufactured home")):
                    o.extend(g)
                    break
            else:
                out.append(g)
        else:
            out.append(g)
    return out


def title_case(s):
    small = {"of", "the", "at", "and", "on", "in"}
    words = s.lower().split()
    return " ".join(w if (i and w in small) else w.upper() if w in {"adu", "ii", "iii", "llc", "nw", "ne", "sw", "se"} else w.capitalize()
                    for i, w in enumerate(words))


def build(permits, today):
    # Keep housing permits with coordinates. Commercial site work only if it names homes.
    keep, dropped_mixed = [], []
    for p in permits:
        if p["lat"] is None or p["lng"] is None:
            continue
        # Commercial site work and "Mixed Use Building" permits count only when the text names a
        # number of homes. The county files fire stations (crew quarters) and commercial
        # buildings with a caretaker/manager apartment as mixed use too.
        if p["type"] in ("SDAP-COMM", "C-MIXED") and not text_units(p["desc"]):
            dropped_mixed.append(p)
            continue
        if p["type"] in LAND_USE_TYPES and not (text_units(p["desc"]) or p["lots"]):
            continue
        p["units"] = permit_units(p)
        p["stage"] = permit_stage(p)
        keep.append(p)

    mixed = [p for p in dropped_mixed if p["type"] == "C-MIXED"]
    if mixed:
        print(f"county: {len(mixed)} mixed-use permits skipped (no home count in text): "
              + "; ".join(sorted({p['desc'][:50] for p in mixed})), file=sys.stderr)

    # Group: same name prefix, within 1.5 km. Individual houses named after an
    # owner ("SMITH - new SFR") have generic keys, so only group house permits
    # when the name looks like a development (3+ permits share it nearby).
    by_key = defaultdict(list)
    for p in keep:
        by_key[(project_key(p) or p["permit"])].append(p)

    groups = []
    for key, ps in by_key.items():
        clusters = []
        for p in sorted(ps, key=lambda p: p["submitted"] or ""):
            for c in clusters:
                if km(c[0], p) < 1.5:
                    c.append(p)
                    break
            else:
                clusters.append([p])
        for c in clusters:
            singles = all(HOME_BUILDING_TYPES.get(x["type"]) in ("House", "ADU", "Manufactured home") for x in c)
            if singles and len(c) < 3:
                groups += [[x] for x in c]
            else:
                groups.append(c)

    groups = merge_prefix_groups(groups)

    projects = []
    for c in groups:
        live = [p for p in c if p["stage"] != "dead"] or c
        bldg = [p for p in live if p["type"] in HOME_BUILDING_TYPES]
        land = [p for p in live if p["type"] in LAND_USE_TYPES]

        bldg_units = sum(p["units"] or 0 for p in bldg)
        land_units = max([p["units"] or 0 for p in land] or [0])
        units = max(bldg_units, land_units) or None

        if bldg:
            ranks = [RANK.get(p["stage"], 0) for p in bldg]
            if all(r == RANK["complete"] for r in ranks) and land_units <= bldg_units:
                stage = "complete"
            elif any(r >= RANK["construction"] for r in ranks):
                stage = "construction"
            else:
                stage = max((p["stage"] for p in bldg), key=lambda s: RANK.get(s, 0))
        else:
            stage = max((p["stage"] for p in live), key=lambda s: RANK.get(s, 0))
            if stage == "complete":
                stage = "approved"
        if stage == "dead":
            stage = "stalled"

        dates = [d for p in c for d in (p["submitted"], p["approved"], p["issued"], p["finaled"]) if d]
        last = max(dates) if dates else None
        stalled_from = None
        if stage in ("applied", "approved") and last and (today - date.fromisoformat(last)).days > STALL_DAYS:
            stalled_from, stage = stage, "stalled"
        review = None
        if stage == "construction" and last and (today - date.fromisoformat(last)).days > REVIEW_DAYS:
            open_ = [p for p in bldg if p["stage"] == "construction"]
            if open_:
                review = (f"{len(open_)} building permit{'s' if len(open_) > 1 else ''} issued but never finaled; "
                          f"no permit activity since {last}. It may be finished, or work may have stopped.")
            else:
                review = (f"Building permits cover {bldg_units} of {land_units} planned homes, all finaled; "
                          f"no new permits since {last}. The rest may be built under other names, or not yet started.")

        lead = max(c, key=lambda p: (p["units"] or 0, p["type"] in LAND_USE_TYPES))
        kinds = [HOME_BUILDING_TYPES.get(p["type"]) or LAND_USE_TYPES.get(p["type"]) for p in c]
        kinds = [k for k in kinds if k]
        kind = "Apartments" if "Apartments" in kinds else "Mixed use" if "Mixed use" in kinds else \
            "Townhomes" if "Townhomes" in kinds else max(set(kinds), key=kinds.count) if kinds else "Housing"
        if len(c) > 1 and kind in ("House", "Short plat"):
            kind = "Subdivision"
        if kind == "Housing" and re.search(r"apartment|multi-?family", " ".join(p["desc"] for p in c), re.I):
            kind = "Apartments"

        key = project_key(lead)
        # Small owner projects (a house, ADU or duplex; under 3 permits, at most 4 homes) are
        # named after the owner in the county data. Show the kind instead of the name.
        generic = len(c) < 3 and (units or 0) <= 4 and kind in ("House", "ADU", "Manufactured home", "House + ADU", "Duplex")
        name = (title_case(key) if key and not generic else kind) or kind
        pid = re.sub(r"[^a-z0-9]+", "-", f"{key or lead['permit']}-{lead['permit']}".lower()).strip("-")

        proj = {
            "id": pid, "name": name, "kind": kind, "units": units,
            "stage": stage, "stalledFrom": stalled_from, "review": review,
            # Date the last building permit was finaled (or got a TCO); None unless Complete.
            "completed": max((p["finaled"] or p.get("tco") or "" for p in bldg), default="") or None
                         if stage == "complete" else None,
            "address": lead["address"] if lead["address"] and "NO SITUS" not in lead["address"] else None,
            "area": (lead["area"] or "").split(",")[0] or None, "zone": lead["zone"], "zoneName": lead["zoneName"],
            "lat": round(sum(p["lat"] for p in c) / len(c), 6),
            "lng": round(sum(p["lng"] for p in c) / len(c), 6),
            "description": lead["desc"], "applicant": lead["applicant"],
            "firstFiled": min((p["submitted"] for p in c if p["submitted"]), default=None),
            "lastActivity": last,
            "permits": [{
                "number": p["permit"], "type": p["typeDesc"] or p["type"], "status": (p["rawStatus"] or "").title(),
                "stage": p["stage"], "units": p["units"], "submitted": p["submitted"], "issued": p["issued"],
                "finaled": p["finaled"], "tco": p.get("tco"), "description": p["desc"], "url": p["url"], "noa": p["noa"],
            } for p in sorted(c, key=lambda p: p["submitted"] or "")],
            "source": "Kitsap County DCD",
        }
        if generic:
            # Single homes are usually named after the owner ("SMITH - New SFR"). Keep owners'
            # names off the public map: drop the applicant and the leading name in the text.
            strip = lambda t: re.sub(r"^[^-]{1,60}?\s+-\s+", "", t or "")
            proj["applicant"] = None
            proj["description"] = strip(proj["description"])
            for x in proj["permits"]:
                x["description"] = strip(x["description"])
        projects.append(proj)

    return projects


def apply_overrides(projects):
    """Hand corrections from data/overrides.json, e.g.
    {"<id>": {"stage": "complete", "note": "...", "sourceUrl": "...", "verified": "2026-12-21"}}"""
    overrides = json.loads(OVERRIDES.read_text()) if OVERRIDES.exists() else {}
    ids = {p["id"] for p in projects}
    for pid in overrides:
        if pid not in ids:
            print(f"warning: override for unknown project id {pid!r}", file=sys.stderr)
    for p in projects:
        o = overrides.get(p["id"])
        if o:
            p.update(o)
            p["overridden"] = sorted(k for k in o if k not in ("note", "sourceUrl", "verified"))
            if "stage" in o or "units" in o:
                p["review"] = None


def fetch_city_limits():
    """City boundaries, shaded on the map as 'not yet tracked'."""
    names = {"PB": "Poulsbo", "BR": "Bremerton", "PO": "Port Orchard", "BI": "Bainbridge Island"}
    q = urllib.parse.urlencode({"where": "1=1", "outFields": "NAME", "outSR": 4326, "geometryPrecision": 5,
                                "maxAllowableOffset": 0.0002, "f": "geojson"})
    url = f"{SVC}/Incorporated_City_Limit_Outlines/FeatureServer/0/query?{q}"
    with urllib.request.urlopen(url, timeout=60) as r:
        d = json.load(r)
    for feat in d["features"]:
        feat["properties"] = {"name": names.get(feat["properties"]["NAME"], feat["properties"]["NAME"])}
    (ROOT / "data" / "city_limits.geojson").write_text(json.dumps(d))


def main():
    fetch_city_limits()
    rows = {n: fetch(n, u) for n, u in FEEDS.items()}
    if "--raw-only" in sys.argv:
        return
    merged = {}
    for name in ("major", "dcd"):  # dcd wins on conflicts (it is refreshed more often)
        for a in rows[name]:
            p = norm(a)
            if p["permit"]:
                merged[p["permit"]] = {**merged.get(p["permit"], {}), **{k: v for k, v in p.items() if v is not None}}
    permits = [{**{k: None for k in norm({})}, **p} for p in merged.values()]

    # Attach TCOs to their parent permit, then drop them from the permit list.
    tcos = {}
    for p in permits:
        if p["type"] in TCO_TYPES and (p["issued"] or p["finaled"]):
            parent = re.sub(r"TCO\d*$", "", p["permit"])
            tcos[parent] = min(filter(None, [tcos.get(parent), p["issued"] or p["finaled"]]))
    permits = [p for p in permits if p["type"] not in TCO_TYPES]
    for p in permits:
        p["tco"] = tcos.get(p["permit"])

    today = date.today()
    projects = build(permits, today)
    try:  # city sources: a failure here shouldn't block the county refresh
        import fetch_poulsbo
        projects += fetch_poulsbo.run(today)
    except Exception as err:  # noqa: BLE001
        # Keep yesterday's Poulsbo projects rather than dropping them from the map.
        previous = json.loads(OUT.read_text())["projects"] if OUT.exists() else []
        kept = [p for p in previous if p.get("area") == "City of Poulsbo"]
        projects += kept
        print(f"warning: Poulsbo fetch failed ({err}); kept {len(kept)} projects from the last run", file=sys.stderr)
        if "GITHUB_ACTIONS" in os.environ:
            print(f"::warning title=Poulsbo fetch failed::{err}")
    apply_overrides(projects)
    projects.sort(key=lambda p: -(p["units"] or 0))
    out = {
        "builtAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stages": [{"id": i, "label": l, "color": c} for i, l, c in STAGES],
        "coverage": "Unincorporated Kitsap County (DCD permits submitted 2020 or later); "
                    "City of Poulsbo (land-use cases the city lists as active).",
        "projects": projects,
    }
    OUT.write_text(json.dumps(out, indent=1))
    homes = sum(p["units"] or 0 for p in projects)
    print(f"wrote {OUT.relative_to(ROOT)}: {len(projects)} projects, {homes} homes", file=sys.stderr)

    # Worklist of projects whose stage the data can't settle; fix them in data/overrides.json.
    review = [p for p in projects if p.get("review")]
    with open(ROOT / "data" / "review.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "name", "area", "units", "stage", "lastActivity", "reason", "smartgov"])
        for p in review:
            w.writerow([p["id"], p["name"], p["area"], p["units"], p["stage"], p["lastActivity"], p["review"],
                        next((x["url"] for x in p["permits"] if x["url"]), "")])
    print(f"wrote data/review.csv: {len(review)} projects need a human look", file=sys.stderr)


if __name__ == "__main__":
    main()
