#!/usr/bin/env python3
"""Housing projects in the City of Poulsbo, from two public city sources.

1. "Permit_Activity" ArcGIS layer behind the city's Active Land Use map
   (https://active-land-use-permits-cityofpoulsbo.hub.arcgis.com): land-use cases
   with coordinates, status, and project descriptions (home counts come from these).
2. The Land Use Applications page (https://poulsbo.gov/land-use-applications/):
   staff sort cases into "Under review", "Currently under construction" and
   "Approved, not yet under construction". It is more current than the layer and
   sets the stage. Cases only on the page are placed on their parcel (from the page,
   or from data/poulsbo_parcels.json). SmartGov pages are never fetched: the portal's
   robots.txt disallows automated access.

Poulsbo does not publish building permits, so "Complete" is never known directly:
the city drops a project from both lists when it is done. data/poulsbo_seen.json
remembers every case ever seen, so finished projects stay on the map (flagged
for review) instead of vanishing.

Called by fetch_county.py; run alone to print a summary:  python3 scripts/fetch_poulsbo.py
"""
import html
import json
import re
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEEN = ROOT / "data" / "poulsbo_seen.json"
PARCEL_FILE = ROOT / "data" / "poulsbo_parcels.json"  # {"P-..": "parcel no."} for cases the city lists without one
SVC = "https://services9.arcgis.com/em8ydubtfJ7H3Rlq/arcgis/rest/services"
LAYER = f"{SVC}/Permit_Activity/FeatureServer/0/query"
PARCELS = f"{SVC}/Poulsbo_Parcel_Addr/FeatureServer/0/query"
PAGE = "https://poulsbo.gov/land-use-applications/"
UA = {"User-Agent": "Mozilla/5.0 (compatible; kitsap-housing-tracker)"}

SECTIONS = [  # heading on the page -> stage
    ("Currently Under Review", "applied"),
    ("Currently Under Construction", "construction"),
    ("Not Yet Under Construction", "approved"),
]
LAYER_STAGE = {"OPEN": "applied", "TECH COMPLETE": "applied", "APPROVED": "approved",
               "NOD ISSUED": "approved", "CLOSED": "approved"}
RANK = {"applied": 1, "approved": 2, "construction": 3, "complete": 4}
FILE_RX = re.compile(r"P\s*[-–]\s*\d{2}-\d{2}-\d{2}-\d{2}")
HOUSING_TYPE_RX = re.compile(r"SUBDIVISION|PLANNED RESIDENTIAL|PLAT|PRD", re.I)
HOUSING_TEXT_RX = re.compile(r"residen|apartment|townho|dwelling|duplex|single[- ]family|cottage", re.I)
HOUSING_NAME_RX = re.compile(r"townho|apartment|residence|cottage|estates|village|\bplat\b|subdivision|prd", re.I)
NOT_HOUSING_RX = re.compile(r"\bhotel|guest rooms|warehouse|clinic|school|maintenance (facility|building)|"
                            r"oil change|commercial center|recreation(al)? (center|facility)", re.I)

ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen " \
       "sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
WORDNUM = {w: i for i, w in enumerate(ONES)}
WORDNUM.update({t: i * 10 for i, t in enumerate(TENS) if i >= 2})
WORDNUM.update({f"{t}-{o}": i * 10 + j for i, t in enumerate(TENS) if i >= 2 for j, o in enumerate(ONES[1:10], 1)})
NUM = r"(\d{1,4}|" + "|".join(sorted(WORDNUM, key=len, reverse=True)) + r")"
UNITS_RX = re.compile(
    NUM + r"\)?\s*[- ]?\s*(?:new\s+|attached\s+|detached\s+|single[- ]family\s+|residential\s+|market[- ]rate\s+|"
    r"multi[- ]?family\s+|affordable\s+|senior\s+|townhome\s+)*"
    r"(units?|apartments?|townhomes?|townhouses?|lots?|dwellings?|homes|residences|cottages|duplex(?:es)?)\b", re.I)
MAX_UNITS_RX = re.compile(r"(?:maximum|max\.?|up to)\s+(?:of\s+)?(?:units?\s+)?" + NUM + r"(?:\s+units?)?", re.I)


def get_json(url, params):
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=UA), timeout=60) as r:
        d = json.load(r)
    if "error" in d:
        raise RuntimeError(d["error"])
    return d


def n(s):
    s = s.lower()
    return int(s) if s.isdigit() else WORDNUM.get(s)


def text_units(desc):
    """Home count from a project description. Separate buildings in separate sentences are added up
    ("The Nøra ... 40 residential units. Valari ... 44 units" -> 84); otherwise the largest count wins."""
    if not desc:
        return None
    m = MAX_UNITS_RX.search(desc)
    if m and n(m.group(1)):
        return n(m.group(1))
    per_sentence = []
    for sent in re.split(r"(?<=[.;])\s+", desc):
        if re.search(r"commercial|short term lease|guest", sent, re.I) and not re.search(r"residential|apartment", sent, re.I):
            continue
        counts = []
        for m in UNITS_RX.finditer(sent):
            k = n(m.group(1))
            if not k or k > 2000:
                continue
            if m.group(2).lower().startswith("duplex"):
                k *= 2
            counts.append(k)
        if counts:
            per_sentence.append((max(counts), bool(re.search(r"building", sent, re.I))))
    if not per_sentence:
        return None
    if len(per_sentence) > 1 and all(b for _, b in per_sentence):
        return sum(k for k, _ in per_sentence)
    return max(k for k, _ in per_sentence)


def ms(v):
    return datetime.fromtimestamp(v / 1000, timezone.utc).date().isoformat() if v else None


def fetch_layer():
    d = get_json(LAYER, {"where": "1=1", "outFields": "*", "returnGeometry": "false", "f": "json"})
    out = {}
    for f in d["features"]:
        a = f["attributes"]
        num = norm_file(a["Permit_Number"])
        out[num] = {
            "number": num, "name": (a["Project_Name"] or "").strip() or None,
            "type": (a["Permit_Type"] or "").replace("P - ", "").title(),
            "status": (a["Permit_Status"] or "").upper(), "description": (a["Project_Description"] or "").strip(),
            "parcel": a["Parcel_No"], "address": a["Site_Address"] if a["Site_Address"] and "NO SITUS" not in a["Site_Address"] else None,
            "submitted": ms(a["Date_Submitted"]), "approved": ms(a["Date_Approved"]), "issued": ms(a["Date_Issued"]),
            "lat": a["Latitude"], "lng": a["Longitude"],
        }
    return out


def norm_file(s):
    return re.sub(r"\s+", "", (s or "").replace("–", "-")).upper()


def fetch_page():
    """Parse the land-use page into {file number: {stage, name, step, url, parcel, type}}."""
    with urllib.request.urlopen(urllib.request.Request(PAGE, headers=UA), timeout=60) as r:
        raw = r.read().decode("utf-8", "ignore")
    body = raw[raw.find("entry-content"):]
    links = {norm_file(html.unescape(re.sub(r"<[^>]+>", "", t))): u
             for u, t in re.findall(r'href="([^"]*smartgovcommunity[^"]*)"[^>]*>(.*?)</a>', body, re.S)}
    text = re.sub(r"<(script|style).*?</\1>", "", body, flags=re.S)
    lines = [re.sub(r"\s+", " ", l.replace("\xa0", " ")).strip(" :|") for l in
             html.unescape(re.sub(r"<[^>]+>", "\n", text)).split("\n")]
    lines = [l for l in lines if l]
    marks = [i for i, l in enumerate(lines) if l.lower() == "project file number"]
    junk = re.compile(r"quick facts|updated throughout|handout|^\.$|^here$|^\)$|^\(to view", re.I)

    out, stage = {}, None
    for i, line in enumerate(lines):
        for heading, st in SECTIONS:
            if heading.lower() in line.lower():
                stage = st
        if not stage:
            continue
        m = FILE_RX.fullmatch(line.replace(" ", "")) or FILE_RX.fullmatch(line)
        if not m:
            continue
        num = norm_file(m.group(0))
        e = {"stage": stage, "url": links.get(num)}
        if stage == "applied" and i - 1 in marks:
            # Block layout: Name [Quick Facts...] / Project File Number / file / Location / Parcel ... /
            # Permit Type / ... / Current Process Step / ... / <next block's name>
            k = marks.index(i - 1)
            back = [l for l in lines[max(0, i - 5):i - 1] if not junk.search(l)]
            e["name"] = back[-1] if back else None
            end = marks[k + 1] if k + 1 < len(marks) else len(lines)
            block = [l for l in lines[i + 1:end] if not junk.search(l)]
            if k + 1 < len(marks):  # drop the next block's name (and its handout lines)
                block = block[:-1]
            block = block[:next((j for j, l in enumerate(block) if l.startswith("Notes/FYI")), len(block))]
            joined = " | ".join(block)
            pm = re.search(r"Parcels?\s*\|?\s*(\d{6}-\d-\d{3}-\d{4})", joined)
            e["parcel"] = pm.group(1) if pm else None
            lm = re.search(r"Location \| ([^|]+)", joined)
            e["location"] = lm.group(1).strip() if lm and not pm else None
            sm = re.search(r"Current Process Step \| (.*)$", joined)
            e["step"] = re.sub(r"\s*\|\s*", " ", sm.group(1)).replace(" .", ".").strip() if sm else None
            tm = re.search(r"Permit Type \| ([^|]+)", joined)
            e["type"] = tm.group(1).strip() if tm else None
        elif stage == "applied":
            continue
        else:  # table rows: Name / File No. / Location / Application Type
            e["name"], e["location"], e["type"] = lines[i - 1], lines[i + 1], lines[i + 2]
        out[num] = e
    if not out:
        raise RuntimeError("Poulsbo land-use page: no file numbers found (layout changed?)")
    return out


def parcel_points(parcels):
    parcels = sorted({p for p in parcels if p})
    if not parcels:
        return {}
    d = get_json(PARCELS, {"where": "ACCT_NO IN (%s)" % ",".join(f"'{p}'" for p in parcels),
                           "outFields": "ACCT_NO", "returnCentroid": "true", "returnGeometry": "false",
                           "outSR": 4326, "f": "json"})
    return {f["attributes"]["ACCT_NO"]: (f["centroid"]["y"], f["centroid"]["x"]) for f in d["features"] if f.get("centroid")}


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def clean_name(s):
    s = re.sub(r"\s*\((?:[^)]*)\)", "", s or "")
    s = re.sub(r"\b(Planned Residential Development|Preliminary Subdivision|Site Plan Review|SPR|PRD|CUP|ULS|"
               r"Prelminary|Preliminary Plat|and Design Review|Unit Lot Subdivision|Binding Site Plan)\b.*$", "", s, flags=re.I)
    return re.sub(r"\s+(and|&|,)\s*$", "", s.strip(" ,-")).strip() or None


def run(today=None, log=sys.stderr):
    today = today or date.today()
    layer, page = fetch_layer(), fetch_page()
    seen = json.loads(SEEN.read_text()) if SEEN.exists() else {}

    # Merge: page sets stage/step/link; layer gives coordinates and description; history fills the rest.
    cases = {}
    for num in set(layer) | set(page) | set(seen):
        c = {**seen.get(num, {}).get("case", {}), **layer.get(num, {})}
        if num in page:
            pg = page[num]
            c.update({k: v for k, v in pg.items() if v and k not in ("stage",)})
            c["pageStage"] = pg["stage"]
            c["name"] = layer.get(num, {}).get("name") or pg.get("name")
        c["number"] = num
        c["onPage"], c["inLayer"] = num in page, num in layer
        if c["onPage"] or c["inLayer"]:
            seen[num] = {"case": {k: v for k, v in c.items() if k not in ("onPage", "inLayer")},
                         "firstSeen": seen.get(num, {}).get("firstSeen", today.isoformat()),
                         "lastSeen": today.isoformat()}
        c["lastSeen"] = seen.get(num, {}).get("lastSeen")
        cases[num] = c

    # Page-only cases without a parcel: take it from data/poulsbo_parcels.json (kept by hand).
    # SmartGov's robots.txt disallows automated access to case pages, so we don't fetch them.
    manual = json.loads(PARCEL_FILE.read_text()) if PARCEL_FILE.exists() else {}
    for c in cases.values():
        if c.get("lat") is None and not c.get("parcel"):
            c["parcel"] = manual.get(c["number"])

    # Place cases that lack coordinates on their parcel.
    pts = parcel_points(c.get("parcel") for c in cases.values() if c.get("lat") is None)
    for c in cases.values():
        if c.get("lat") is None and c.get("parcel") in pts:
            c["lat"], c["lng"] = pts[c["parcel"]]

    # Keep housing.
    housing, skipped = [], []
    for c in cases.values():
        desc, name, typ = c.get("description") or "", c.get("name") or "", c.get("type") or ""
        c["units"] = text_units(desc)
        is_housing = not NOT_HOUSING_RX.search(f"{name} {desc}") and (
            HOUSING_TYPE_RX.search(typ) or HOUSING_TEXT_RX.search(desc) or HOUSING_NAME_RX.search(name))
        if not is_housing:
            if not desc and not HOUSING_NAME_RX.search(name):
                skipped.append(f"{c['number']} {name or '?'}")
            continue
        if c.get("lat") is None:
            skipped.append(f"{c['number']} {name or '?'} (no location: add its parcel to data/poulsbo_parcels.json)")
            continue
        housing.append(c)

    # Group cases on the same parcel or with the same project name (e.g. Oslo Bay's two files).
    parent = {c["number"]: c["number"] for c in housing}
    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    by = defaultdict(list)
    for c in housing:
        for k in (("parcel", c.get("parcel")), ("name", slug(clean_name(c.get("name")) or "")[:24])):
            if k[1]:
                by[k].append(c["number"])
    for nums in by.values():
        for x in nums[1:]:
            parent[find(x)] = find(nums[0])
    groups = defaultdict(list)
    for c in housing:
        groups[find(c["number"])].append(c)

    projects = []
    for g in groups.values():
        g.sort(key=lambda c: c.get("submitted") or "")
        stages = [c.get("pageStage") or LAYER_STAGE.get(c.get("status"), "applied") for c in g]
        stage = max(stages, key=lambda s: RANK[s])
        lead = max(g, key=lambda c: (c["units"] or 0, bool(c.get("description"))))
        units = max((c["units"] or 0 for c in g), default=0) or None
        listed = any(c["onPage"] or c["inLayer"] for c in g)
        dates = [d for c in g for d in (c.get("submitted"), c.get("approved"), c.get("issued")) if d]
        review = None
        if not listed:
            last = max(c.get("lastSeen") or "" for c in g)
            review = (f"No longer listed by the city (last seen {last}, {stage}). "
                      "Poulsbo removes finished projects, so it is probably complete.")
        elif not any(c.get("pageStage") for c in g):
            review = "In the city's map layer but not on its land-use page, so the stage comes from the permit status only."
        elif units is None:
            review = "The city's listing gives no home count; check the project documents in SmartGov."
        step = next((c.get("step") for c in g if c.get("step")), None)
        name = clean_name(lead.get("name")) or lead["number"]
        text = " ".join(c.get("description") or "" for c in g).lower()
        kind = ("Apartments" if re.search(r"apartment|multi-?family|mixed use", text + name.lower())
                else "Townhomes" if re.search(r"townho|duplex", text + name.lower())
                else "Subdivision" if re.search(r"lots?\b|subdivi|plat|prd", text + " ".join(c.get("type") or "" for c in g).lower())
                else "Housing")
        projects.append({
            "id": "poulsbo-" + slug(f"{name}-{lead['number']}"),
            "name": name, "kind": kind, "units": units, "stage": stage, "stalledFrom": None, "review": review, "completed": None,
            "address": lead.get("address") or lead.get("location"),
            "area": "City of Poulsbo", "zone": None, "zoneName": None,
            "lat": round(sum(c["lat"] for c in g) / len(g), 6), "lng": round(sum(c["lng"] for c in g) / len(g), 6),
            "description": lead.get("description") or "", "applicant": None,
            "firstFiled": min(dates, default=None), "lastActivity": max(dates, default=None),
            "cityStep": step,
            "permits": [{
                "number": c["number"], "type": c.get("type") or "Land use", "status": (c.get("status") or "").title()
                or {"applied": "Under review", "approved": "Approved", "construction": "Under construction"}.get(c.get("pageStage"), ""),
                "stage": c.get("pageStage") or LAYER_STAGE.get(c.get("status"), "applied"), "units": c["units"],
                "submitted": c.get("submitted"), "issued": c.get("issued"), "finaled": None, "tco": None,
                "description": c.get("description") or "", "url": c.get("url"), "noa": None,
            } for c in g],
            "source": "City of Poulsbo Planning (land-use applications page + Active Land Use map)",
        })

    SEEN.write_text(json.dumps(seen, indent=1, ensure_ascii=False))
    print(f"poulsbo: {len(layer)} in map layer, {len(page)} on land-use page -> {len(projects)} housing projects", file=log)
    if skipped:
        print("poulsbo: not mapped (not housing, or no location/description): " + "; ".join(sorted(skipped)), file=log)
    return projects


if __name__ == "__main__":
    for p in sorted(run(), key=lambda p: -(p["units"] or 0)):
        print(f"{p['units']!s:>5} {p['stage']:12} {p['kind']:11} {p['name'][:42]:42} {', '.join(x['number'] for x in p['permits'])}"
              f"{'  ⚑ ' + p['review'][:60] if p['review'] else ''}")
