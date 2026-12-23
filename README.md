# Kitsap Development

This project is inspired by [Spokane Rising's Spokane in Progress](https://projects.spokanerising.com) development map: a map of housing projects, with each circle colored by stage and sized by number of homes.

## Run it

```sh
python3 scripts/fetch_county.py     # refresh data/projects.json (about 30 s, stdlib only)
python3 -m http.server 8765         # then open http://localhost:8765
```

It is a static site (`index.html`, `app.js`, `style.css`, `data/`), so it can be hosted anywhere.

## Publish (GitHub Pages)

`.github/workflows/refresh-and-deploy.yml` refreshes the data every morning (about 5–6 am Pacific), commits the updated `data/` files, and deploys the site. One-time setup:

1. Create an empty repository on github.com: no README, license or .gitignore.
2. Push this folder:
   ```sh
   git remote add origin https://github.com/<you>/<repo>.git
   git push -u origin main
   ```
3. In the repo, go to **Settings → Pages → Build and deployment → Source** and choose **GitHub Actions**.
4. Go to **Actions → Refresh data and deploy → Run workflow**. The site appears at `https://<you>.github.io/<repo>/`.

After that:
- **Code changes:** pushing to `main` redeploys within a minute or two. Code pushes don't refetch data.
- **Data:** refreshes on the daily schedule, or on demand with **Run workflow**.
- **Failed refresh:** the old site stays up, and GitHub emails you. A Poulsbo failure only logs a warning, and the county data still updates.
- **Corrections:** edits to `data/overrides.json` or `data/poulsbo_parcels.json` take effect at the next refresh. Push them, then click **Run workflow** to see them right away.
- **Custom domain:** set it under Settings → Pages.

Only the page files and the two data files it loads are published (see "Assemble site" in the workflow). Scripts, `review.csv` and history files stay in the repo.

### Privacy

Small owner projects (a house, ADU or duplex) are shown by type ("House", "ADU") rather than by name. Their applicant and the owner name at the start of the county's description are removed in `fetch_county.py`. Developments keep their names, and so do applicants for subdivisions and multifamily projects.

## Data sources

| Area | System | Machine-readable? | Status here |
|---|---|---|---|
| Unincorporated county (Silverdale, Central Kitsap, Kingston, Port Orchard and Bremerton UGAs, etc.) | Kitsap DCD, [SmartGov](https://co-kitsap-wa.smartgovcommunity.com) | **Yes.** ArcGIS feature services on the [county open data hub](https://kitsap-od-kitcowa.hub.arcgis.com/), geocoded, refreshed often | ✅ Included |
| [Bremerton](https://www.bremertonwa.gov/307/Online-Permitting-Inspection) | Its own SmartGov portal, plus [monthly permit PDFs](https://bremertonwa.gov/310/Permit-Statistics) | Not as open data | ⏳ Not yet |
| [Poulsbo](https://poulsbo.gov/land-use-applications/) | SmartGov (since Jan 2026) | **Land-use cases only:** an ArcGIS layer behind the [Active Land Use map](https://active-land-use-permits-cityofpoulsbo.hub.arcgis.com), plus the [land-use applications page](https://poulsbo.gov/land-use-applications/) | ✅ Included (`scripts/fetch_poulsbo.py`) |
| [Port Orchard](https://www.portorchardwa.gov/372/Online-Permitting) | SmartGov | Not as open data | ⏳ Not yet |
| [Bainbridge Island](https://www.bainbridgewa.gov/157/Building-Division) | City system | Not as open data | ⏳ Not yet |

Feeds used by `scripts/fetch_county.py`, all from `services6.arcgis.com/qt3UCV9x5kB4CwRA`:

- `Permit_Activity_DCD_Permits_view`: every DCD permit submitted since 2020. Each has a location, jurisdiction, zone, status, dates, a `Units` field, a SmartGov link and a notice-of-application PDF.
- `MajorPermitActivity2026_view`: the county's curated list of major permits. It adds lot counts and a few land-use cases.
- `Incorporated_City_Limit_Outlines`: the city boundaries, shaded on the map as "not yet tracked."
- Ignore the hub's older `Permits` table. It is the legacy system, and county permits in it stop around 2013.

### Poulsbo

`fetch_county.py` calls `fetch_poulsbo.py`, which combines two city sources:

- **The `Permit_Activity` layer** (`services9.arcgis.com/em8ydubtfJ7H3Rlq`, behind the city's Active Land Use map): about 27 active land-use cases with coordinates, status and a written project description. Home counts are parsed from the descriptions ("138 detached single-family lots", "Maximum units 464", "Twenty-five residential units", "Eight Duplex" = 16).
- **The land-use applications page** (scraped HTML): staff sort cases into *Under review*, *Currently under construction* and *Approved, not yet under construction*. This sets each project's **stage** and supplies the "Current Process Step" note and direct SmartGov links. The page is more current than the layer. Cases that are only on the page are placed on their parcel, using the parcel number from the page or the case's SmartGov record, looked up in the city's `Poulsbo_Parcel_Addr` layer.

Limits:
- Poulsbo doesn't publish building permits, so there is no unit-by-unit progress and no "Complete" stage.
- "Under construction" on the city page includes site work such as grading and utilities, not just buildings.
- The city removes a project from both lists when it's done. `data/poulsbo_seen.json` remembers every case ever seen, so a dropped project stays on the map with a review flag ("probably complete"). **Keep this file:** commit it, and don't delete it between runs.
- The script logs cases it skips, for example Fernwood II, which has no description or location. Add those by hand if needed.
- If the city redesigns the page, the scraper raises an error. The county data still refreshes.

## How projects are built

1. **Filter to housing:** building permits that create homes (houses, ADUs, duplexes, townhomes, multifamily and mixed use) plus land-use steps (preliminary and final plats, short plats, PBDs, and site work whose text names homes).
2. **Group permits into projects:** by the name before " - " in the permit description (for example, "MEADOWDALE APTS - Building A"), within 1.5 km. Names that are prefixes of each other are merged ("Arborwood" and "Arborwood Pulte"). Single houses named after their owner stay single, and the map hides them by default.
3. **Count homes:** the larger of (a) the sum of building-permit units and (b) the count in land-use text, such as "500 single family lots". For commercial permits, the `Units` field often holds square footage, so the count comes from the description text instead.
4. **Assign a stage:** Applied, then Approved, then Under construction (a building permit has been issued), then Complete (all building permits finaled). A project is **Stalled** after 2 years with no activity while Applied or Approved. The public feed does not show pre-application meetings, so there is no "under exploration" stage yet.

   - A building permit also counts as complete if it has a **temporary certificate of occupancy** (`<permit>TCO` in the feed, e.g. `22-03578TCO`): people are living there even though the permit isn't closed out yet.
5. **Flag for review:** a project that is "Under construction" but has had no permit activity for 3+ years gets a `review` note, and it is listed in `data/review.csv` with its SmartGov link. The data can't tell "finished, never finaled" apart from "work stopped," so a person has to check.

### "Active since" filter

The header dropdown counts a project as active since a date if it was in progress at any point after that date:

- **Applied, approved or under construction:** always included, because they're still in progress today.
- **Complete:** included if `completed` (the last building permit's final inspection or TCO date) is on or after the date.
- **Stalled:** included if it had permit activity on or after the date.

A project that finished, or went quiet, before the date drops out. The choice is saved in the URL (`?since=2024`). When a period is chosen, the "Complete" stat reads "Completed since …".

### Correcting a project by hand

Check the project's SmartGov record (inspection history), the operator's or leasing website, or Street View. Then add an entry to `data/overrides.json`, keyed by the project `id` (from `review.csv` or the page URL after `#`):

```json
{
  "fieldstone-on-clear-creek-20-06016": {
    "stage": "complete",
    "note": "Open and leasing; final inspection never recorded.",
    "sourceUrl": "https://…",
    "verified": "2026-12-21"
  }
}
```

Any project field can be overridden (`stage`, `units`, `name`, `kind`…). `note`, `sourceUrl` and `verified` appear on the page as a "Hand-corrected" box. Overrides are reapplied on every data refresh. Re-verify them occasionally: if the county later finals the permit, the override becomes redundant and can be deleted.

## Next steps

- [ ] Spot-check Silverdale projects against SmartGov and NOA PDFs; fix with overrides
- [ ] Poulsbo: ask the city whether building permits or certificates of occupancy could be added to the `Permit_Activity` layer (they already use the county's SmartGov export format)
- [ ] Bremerton, Port Orchard: check for a similar land-use map or page; ask each city's permit center or GIS staff whether a permit export or ArcGIS layer exists; otherwise, parse Bremerton's monthly PDF reports, or curate projects by hand from notices of application (SEPA notices, hearing examiner agendas)
- [ ] Add a pre-application or "under exploration" stage from county public notices (`co-kitsap-wa.smartgovcommunity.com/PublicNotice`)
- [ ] Add layers: zoning, transit (Kitsap Transit GTFS), Silverdale Regional Center boundary
