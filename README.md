# health-feeds

Scheduled mirrors of public outbreak, health-alert and travel-health feeds, normalised to one event
schema and served from `raw.githubusercontent.com` (CORS-open). Clients read JSON here instead of
hitting the upstream sources, which are rate-limited (GDELT), bot-blocked (cdc.gov) or slow.
Built the same way as `geo-feeds` and `hazard-feeds`: one GitHub Actions job (`conductor.py`) runs
every feed on its own cadence; each feed publishes its `data/` directory as a single-commit branch.

```
https://raw.githubusercontent.com/Deasus/health-feeds/<feed>/<file>
https://raw.githubusercontent.com/Deasus/health-feeds/extract/events.json   # the merged event list
https://raw.githubusercontent.com/Deasus/health-feeds/status/status.json    # health of every feed
```

## Feeds

| Branch | File | Upstream (verified 2026-10-22) | Cadence | Licence |
|---|---|---|---|---|
| `who` | `don.json` | WHO Disease Outbreak News JSON (`who.int/api/news/diseaseoutbreaknews`) | 30 min | WHO terms: public-health use, attribution, no commercial promotion |
| `who` | `archive.json` | every WHO DON the API holds (3,201, 2004 → today; ~1,000 migrated notices carry a June 2021 date), one compact row each (title, date, link, pathogen, countries, stated counts); not merged into events | 30 min (new DONs only after the first walk) | WHO terms, as above |
| `cdc` | `travel_notices.json` | CDC Travel Health Notices RSS | 1 h | US Government, public domain |
| `cdc` | `nndss.json` | CDC NNDSS weekly provisional counts (Socrata `x9gk-5huc`) | 1 h (weekly data) | public domain |
| `cdc` | `nwss.json` | CDC NWSS wastewater, per-sample (Socrata `j9g8-acpt` SARS-CoV-2, `ymmh-divb` flu A, `xpxn-rzgz` mpox, `45cq-cw4i` RSV, `akvg-8vrb` measles) | 1 h (weekly data) | public domain; `WastewaterSCAN` rows (CC BY-NC) excluded |
| `travel` | `state.json` | US State Department travel advisories RSS | 1 h | public domain |
| `ecdc` | `cdtr.json` | ECDC Communicable Disease Threats Report RSS | 6 h | CC BY 4.0 |
| `hdx` | `datasets.json` | HDX CKAN, outbreak datasets by title; each tagged `hdx:outbreak` (the title names an outbreak) or `hdx:catalogue` (a data series a reader may drop) | 6 h | per dataset (carried on each event) |
| `fda` | `recalls.json` | openFDA food enforcement (ongoing recalls with a pathogen) | 6 h | public domain |
| `fdanotices` | `notices.json`, `events.json` | FDA's same-day company recall announcements (RSS + each page once, every read 30 s apart per www.fda.gov's robots.txt Crawl-delay), every hazard: pathogen, allergen, choking or foreign object, undeclared drug, sterility or particulate, chemical or toxin, physical injury (a drug or device that breaks or cuts; never a food); 60 days; own item schema with hazard, allergens, brands, `products` (the product names from the announcement's own table or list, up to 40), product types, nationwide/states (nationwide also when FDA's title says so; states read only after the distribution words, postal-code lists included, never from a dateline, the firm's home, a "distribution partner", a dose or a link), `excerpt` (the lead sentence, dateline cut), consumer line (phone numbers only: FDA's line is sometimes a person's name), `consumer_action` (the notice's own sentence telling consumers what to do, never one addressed only to the trade (wholesalers, distributors, retailers, hospitals), plus the next when it gives the phone; no e-mail addresses), `parser` (the parser version that read the page; older records are re-read, 3 a run, the oldest parser first). Only those naming a pathogen become events (`events.json`, merged), and one is dropped once `fda` has the enforcement report. A record whose page no longer loads keeps its older `parser` and gains `reread_failed` (when it last failed). | 1 h | US Government site; facts + short excerpt, FDA page linked |
| `fsis` | `notices.json` | USDA FSIS meat, poultry and egg-product recalls and public health alerts, the day FSIS sends them: FSIS's own e-mail bulletins (web copies on content.govdelivery.com, account USFSIS; no robots.txt there, one read every 5 s), addressed by `inbox.json` on the `fsis-inbox` branch, which is filled from the FSIS e-mails the support mailbox receives. FSIS's Recall API is never called from here: FSIS (2026-12-10) allows API clients by one fixed IP address only, so [Deasus/fsis-relay](https://github.com/Deasus/fsis-relay) (one Lightsail server, static IP) makes the call at most every 6 h and this feed reads its `data` branch. The `api` block is the relay's last try: `tried_at`, `status` (e.g. HTTP 403 until FSIS allows the address), `last_ok_at`, `via`, and `records_read_from` (the relay answer whose records are in the file). API records stay out (`API_RECORDS_ON = False`) until the first real answer has been checked and CATALYST and PULSE Web told. Same item shape as `fdanotices` where fields mean the same, plus `kind` (recall / public health alert), `class`, `health_risk`, `recall_number`, `firm_location` (where the firm is, never where it shipped), `pounds`, `establishments`, `full_text` (false: the bulletin carried only FSIS's lead sentence, so class, states and the consumer instruction are not known, not absent) and `fsis_url`. Hazards add `not inspected` and `temperature abuse`. A recall keeps the `id` and `url` it was first held under (the API's record of a recall read from a bulletin joins it by recall number or FSIS page). An empty or error answer never empties the file. 120 days | 1 h | US Government work; facts + short excerpt, FSIS page or bulletin named |
| `paho` | `alerts.json` | PAHO Epidemiological Alerts and Updates (HTML list; title, date, link, pathogen, countries only); a region-wide alert also gets one event per country its own page names by exact name (`countries-from-text`) | 6 h | PAHO documents CC BY-NC-SA 3.0 IGO; no text reproduced |
| `paho` | `documents.json` | the countries read from each region-wide alert's own page (link → countries, status, tries; never PAHO's text), at most 6 pages a run, each once | 6 h | — |
| `wahis` | `events.json` | WOAH WAHIS official animal-disease notifications, zoonoses and HPAI only, with outbreak coordinates (public API behind wahis.woah.org) | 1 h | WOAH: public data, attribution; commercial reuse permission requested (PLAN §4.7) |
| `aphis` | `hpai.json` | USDA APHIS HPAI detections in wild birds and mammals (CSV), one event per US county in 45 days | 6 h | public domain |
| `whispers` | `events.json` | USGS WHISPers wildlife morbidity/mortality events (zoonotic diagnoses and undiagnosed die-offs ≥ 100 animals) | 6 h | public domain |
| `nhsn` | `hrd.json` | CDC NHSN Weekly Hospital Respiratory Data by jurisdiction (Socrata `ua7e-t2fy`): inpatient and ICU beds, occupied, % occupied as CDC publishes it, hospitals reporting; states, DC, territories and USA, newest 15 weeks; not merged into events (capacity, not events) | 24 h (weekly data) | public domain |
| `nrc` | `incidents.json` | U.S. Coast Guard National Response Center incident reports (yearly FOIA workbook `nrc.uscg.mil/FOIAFiles/CY<yy>.xlsx`, ~11 MB, read with If-Modified-Since): reports received in the last 30 days that name a material, with materials (CAS, UN), medium, injuries, evacuations, the stated point or the county centroid; REPORTED initial reports, not validated; no responsible party, caller or street address; own item schema, not merged into events | 24 h (workbook about weekly) | U.S. Government; no licence text on nrc.uscg.mil |
| `gdelt` | `articles.json` | GDELT DOC 2.0, health themes and keywords (one translingual slot per rotation) | 30 min | GDELT terms; headlines © publishers |
| `gnews` | `articles.json` | Google News RSS, 62 health queries in eight languages (English 20; Spanish, French, Portuguese, Arabic, Chinese, Russian, Indonesian 6 each) | 30 min | headlines © publishers; RSS used for discovery |
| `reliefweb` | `disasters.json` | ReliefWeb API v2, disasters typed Epidemic (needs `RELIEFWEB_APPNAME`) | 1 h | attribution |
| `reliefweb` | `reports.json` | ReliefWeb API v2, reports of disaster type Epidemic created in the last 72 h (one call, ≤ 300): `reports` = every report as a row (title, date_created/original/changed, originating organisations, primary country and countries as ISO3, disasters with GLIDE, format, language, URL); `items` = HealthEvents for those with a recognised pathogen (needs `RELIEFWEB_APPNAME`) | 1 h | attribution; reports © their publishers, no report text kept |
| `extract` | `events.json` | the merge of everything above | 15 min | see each event |
| `status` | `status.json` | per-feed health written by the conductor; `alerts` lists news-silence alerts (a news feed with no item dated in 24 h) | 5 min | — |

Not here, and why: CDC HAN (no RSS; cdc.gov blocks non-browser clients, even with a browser user
agent; the syndication API's HAN topic stopped in 2019), HealthMap and Outbreaks Near Me (terms forbid retrieval),
ProMED (paywalled; its RSS is gone), Global.health (non-commercial), Epic Health Alerts (web and email only),
WastewaterSCAN (CC BY-NC), GDELT GEO 2.0 (dead), Eurosurveillance (Cloudflare challenge on the RSS; ECDC's CDTR covers
it), FAO EMPRES-i (no documented API or licence; WAHIS carries the same official notifications), APHIS poultry-flock
and livestock tables (rendered in the browser only; their CSVs stopped in 2025 and 2024, so US poultry and dairy HPAI
come through WAHIS). See `~/PULSE/research/sources-2026-10-22.md` and PLAN §11 (the HealthMap delta, 2026-10-30).

## The event

Every `items[]` entry in every file is one **HealthEvent**:

```
id, kind (outbreak|alert|advisory|recall|surveillance|news), pathogen, pathogen_name,
pathogen_class (viral|bacterial|vectorBorne|foodborne|zoonotic|fungal|unknown),
severity 0–4 + severity_label (INFO|MINOR|MODERATE|SEVERE|EXTREME),
source, source_tier (official|aggregator|news), title, headline, body, instruction,
area, country_code, countries[], admin1, admin1_code, lat, lng, geo_precision (point|admin1|country|none),
region (CINDER Area: unitedStates|canada|latinAmerica|europe|africa|middleEast|asia|oceania|global),
cases, deaths, cases_quote, onset, updated, expires, url (provenance only), facts [[label, value]],
credit, licence, tags[], corroboration, cluster
```

Files are `{generated_at, upstream, credit, licence, count, …, items: [...]}`. Some carry extra
tables: `cdc/nndss.json.table` (every state × condition with a count this week), `cdc/nwss.json.summaries`
(per pathogen, per state: sites, detecting %, rising %), `travel/state.json.advisories` (every
country's current advisory), `gdelt/articles.json.articles` (headline rows).

**The curator pass (`feeds/extract/llm_extract.py`, PLAN §4.6):** with `ANTHROPIC_API_KEY` set, Claude Haiku reads every
news headline once (cached 72 h in `extract/llm_cache.json`, at most 300 new headlines per run, thinking disabled): items
that are not outbreak news are dropped; pathogen, country, a stated place and verbatim counts are filled in; once the item
is corroborated the place becomes a state centroid (`admin1`; a state is tried before a city of the same name, so a bare
"Washington" is the state and only "Washington, D.C." the capital), a US county centroid with the county's radius
(`counties.json`, when the place or the headline names the state) or a city point (GeoNames gazetteer,
`feeds/_shared/gazetteer.py` + `cities.json`, CC BY 4.0, 12,456 cities ≥ 50k plus capitals, ~15 km radius). Official country-level events whose own text names a city are
placed at that city too (`city-from-text`). Without the key the merge runs rule-based only.

**Rules the merge applies (`feeds/extract/build_events.py`):** events older than 45 days are dropped;
`corroboration` counts distinct non-news sources naming the same pathogen in the same country within
21 days of the item (each source from its own dates, per source since 2026-12-04; an undated item never corroborates; a
ReliefWeb report whose originating organisations are all WHO, PAHO, ECDC or WOAH counts as that agency, via its
`corroborates_as`, so WHO's own report on ReliefWeb never corroborates WHO's notice); a news headline is mapped (country centroid) and lifted to MINOR only when corroborated,
otherwise it stays INFO with no coordinates; `cluster` = pathogen | country | admin1 | ISO week.

**Severity rules:** WHO DON → SEVERE · CDC travel notice level 3/2/1 → SEVERE/MODERATE/MINOR ·
State Dept level 4/3/2 with a health reason → SEVERE/MODERATE/MINOR · NNDSS new 52-week high →
MODERATE (≥ 10 cases or a priority pathogen) else MINOR · NWSS measles detection → MODERATE, mpox
detection → MINOR, COVID/flu/RSV rising in ≥ 50 % of a state's sites → MINOR · FDA Class I with a
pathogen → MODERATE · FDA company recall announcement naming a pathogen (`fdanotices`, tag `fda-notice`; same
`source` "FDA recalls", not yet classified by FDA, so no class) → MODERATE · ReliefWeb disaster ongoing/current → MODERATE, alert → MINOR · HDX, ECDC, ReliefWeb reports,
uncorroborated news → INFO.

**Fields beyond the HealthEvent (only on some items):** ReliefWeb report events carry `report` (ReliefWeb id,
`sources` [{name, shortname, type}], `primary_country` and `countries` as ISO3, `disasters` [{name, glide, status}],
`format`, `language`, `date_created`, `date_original`, `date_changed`) and `corroborates_as`.

## The animal and wildlife layer (2026-10-30)

HealthMap's edge over an official-feeds app was animal health (WOAH, FAO), wildlife (the Wildlife Data Integration
Network) and fifteen news languages. `wahis`, `aphis` and `whispers` close the first two: every event they emit is
tagged `animal` plus `wild`/`domestic`, `wildlife`, `wild-bird`, `mammal`, `poultry`, `suspect` (presumptive diagnosis)
or `undiagnosed` (a die-off with no diagnosis yet, pathogen `unknown`). Animal counts live in `facts` (`Animal cases`,
`Animal deaths`, `Detections`), never in `cases`/`deaths`. Only diseases that map to a PULSE pathogen are kept (HPAI,
rabies, West Nile, Rift Valley fever, anthrax, screwworm, Nipah, CCHF, Q fever, brucellosis, tularemia, EEE,
leishmaniasis); African swine fever, foot-and-mouth and the other animal-only diseases stay out, and names that would
collide with a human pathogen (fowl typhoid, avian cholera, duck plague, avian mycoplasmosis, bovine TB) are skipped.
In the merge, animal events corroborate news only for HPAI ("bird flu" headlines); a rabies or anthrax report in
animals is its own layer. Severity: MINOR, MODERATE when HPAI is found in mammals or WOAH notes human cases.

**Languages.** `gnews` reads Google News in English, Spanish, French, Portuguese, Arabic, Chinese, Russian and
Indonesian. `feeds/_shared/pathogens.py` carries the pathogen names in each (Arabic and CJK aliases match without
word boundaries) and the outbreak words the generic-pathogen filter needs; a headline becomes an event when a pathogen
is recognised in its own language, and the Haiku curator confirms it and fills the country. Events carry
`["Language", …]` in `facts` and a `lang:<language>` tag; `articles.json` reports `articles_by_language`.

## Geocoding

No upstream except CDC NNDSS ships coordinates. `feeds/_shared/geocode.py` resolves country names,
aliases and ISO2/ISO3 codes to Natural Earth centroids (`centroids.py`, generated from CINDER
Mobile's `boundaries.json` by `tools/build_centroids.py`), plus US/CA/AU states and a few overseas
territories. Names that contain a country's name but never mean it are skipped everywhere ("Sudan virus", "Crimean-Congo",
New Mexico, New Jersey, New South Wales). News headlines (GDELT, Google News) go through `geocode.news_countries` (2026-11-25,
after 8 of 48 board alerts named the wrong country): the outlet's name appended to the headline is removed (" - Jamaica
Observer", " | The Peninsula Qatar"; matched against the article's domain, or a title-case name after " | " or with a
newspaper word), a trailing speaker is dropped when another country remains ("…, Switzerland says"), "turkey", "chile" and
"china" are places only when capitalised and not followed by farm/supply/growers…, and "Georgia" is the country only with
Tbilisi, the Caucasus or the like in the headline. A missed placement is preferred to a wrong one: the curator's country,
when it gives one, replaces whatever the headline rules read. `geo_precision` says how far to trust a point; the app should draw country-precision
events at the centroid with a precision ring, never as a pin. US counties (APHIS, WHISPers) come from the Census
gazetteer (`counties.json`, `tools/build_counties.py`, 3,222 counties): a `point` at the county centroid with
`geo_radius_km` = half the square root of the county's area. WAHIS events sit at the mean of their outbreak coordinates
with a ring that covers them all (`point` ≤ 60 km, `admin1` ≤ 300 km, else `country`).

## Running locally

```sh
git init                                   # the conductor needs a repository (no remote required)
CONDUCTOR_PUSH=0 CONDUCTOR_ONLY=who,cdc,travel,ecdc,hdx,fda,gdelt,gnews,paho,wahis,aphis,whispers python3 conductor.py
CONDUCTOR_PUSH=0 CONDUCTOR_ONLY=extract HF_OFFLINE=1 python3 conductor.py
python3 -m unittest discover -s tests -q   # decoders on fixtures, no network
```

Outputs land in `work/<feed>/data/`. Python 3.9+ and the standard library only.

Secrets (GitHub Actions, all optional): `SOCRATA_APP_TOKEN` (lifts data.cdc.gov throttling),
`OPENFDA_API_KEY` (120,000 requests/day instead of 1,000), `RELIEFWEB_APPNAME` (the app name ReliefWeb approved; enables
the ReliefWeb feed, `disasters.json` and `reports.json`, two calls an hour = 48 a day, and the backfill's ReliefWeb leg;
requested 2026-12-02, not yet approved), `ANTHROPIC_API_KEY` (enables the curator pass; set 2026-10-22). `WAHIS_MAX_REPORT_FETCHES` (default 60) and
`WAHIS_TIME_BUDGET_S` (default 600) cap the per-run detail fetches on a cold start.

## Known sensitivities

- **GDELT** answers a single theme or one keyword OR-group in 14–18 s and refuses OR-ed themes as
  "larger queries" (429). It also throttles a client that has sent several requests in the previous
  minutes, with the same 429 text. The fetcher therefore runs three simple queries per run on a
  rotation, 12 s apart, and merges a rolling 48-hour window; a failed run keeps the previous rows.
  Never call GDELT from the app.
- **cdc.gov** (not data.cdc.gov) returns 403 to non-browser clients. Everything here uses Socrata or
  `wwwnc.cdc.gov` RSS.
- **WHO DON** sorts oldest-first by default and has no geography; countries are read from the title. WHO groups thousands
  with a space, sometimes a no-break or thin space ("10 668 confirmed cases"); counts accept that as well as a comma
  (`events.counts_from_text`). `archive.json` carries `rows_version`: when the derivation changes, the next run re-walks the
  archive once so stored rows are re-derived.
- **State Dept RSS** is ~600 KB for 222 items; health relevance comes from the bolded reasons. Each item's `pubDate` has
  no time ("Wed, 21 Oct 2026"); `parse_date` reads it since 2026-11-25 (before, every advisory had `updated: null`). An
  advisory is in force whatever its date, so the merge never drops it by age; it corroborates news only within 21 days
  of the date it was issued, like any source, and an undated item never corroborates (undated, the run time had let
  advisories corroborate Ebola in Uganda and South Sudan for as long as they were carried).
- **ReliefWeb** needs an approved app name on every call (403 without one), and the app-name request (2 Dec 2026) stated
  a volume: 48 calls a day. The feed makes exactly two calls a run (disasters, then reports) and
  runs hourly (a test holds 24 × 2 = 48); the backfill's ReliefWeb leg makes 1 call + 1 per 999 epidemic reports since
  its `since`, once. The app name rides in the URL: the ReliefWeb fetchers never log a URL. The decoders follow the
  documented response shape and have not seen a real response yet.
- **aphis.usda.gov** 403s browser-like User-Agents (Akamai) but serves the pipeline's own `health-feeds/1.0` UA; keep it.
- **WAHIS** has no documented API: the list endpoint is a POST with the dashboard's filter body and `totalSize`; a report's
  `all-information` carries the coordinates. Details are cached in `wahis/reports.json` so each report is fetched once.
  The API's speed varies 13×: ~1 s per call during the day on 2026-10-30, 13–15 s per call at 05:00Z on 2026-10-31 (the
  first Actions run took 14 min for 60 details). The fetcher stops fetching details after `WAHIS_TIME_BUDGET_S` and
  publishes the rest at country precision; the cache fills over the following hourly runs.
- **WHO DON `$skip`** repeats pages past ~1,100 rows when publication dates tie; the archive walks a `$filter` date cursor
  and keys rows by `UrlName` (DonId is not unique).

## Attribution

Each file and each event names its upstream source, credit line and licence. Credit the original
providers when you reuse the data.
