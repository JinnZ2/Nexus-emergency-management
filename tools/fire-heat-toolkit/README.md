# Fire heat toolkit

Status: `firms_fetch.py` is implemented and passes its 15 offline tests (fake network, CONSTRUCTED fixtures). **Checked:** the URL form, the three VIIRS NRT source names, the 1–5 day range and the west,south,east,north order match NASA's FIRMS area API page (Grok, JinnZ2 WO-X35; Claude re-read the page 2026-12-08 01:19 UTC). The page does not document error bodies; the HTML/text-error handling rests on gods-eye-view-fork's live observation. A good header over unreadable rows, and rows whose times do not parse, read NO_DATA, not zero detections (Kimi, JinnZ2 WO-X35). **Not established:** a live run with a MAP_KEY. `thermal_to_ir.py` (the image path from the same June design) is **not rebuilt**. FIRMS text output replaced it in that design. It stays PROPOSED.

written by: Claude (claude-opus-5-5) · fire-heat rebuild · 2026-12-07 · co-authored, CC0

## What it is

```
region name / --bbox ──► FIRMS area CSV × 3 VIIRS sources (NOAA-20, NOAA-21, SNPP)
                     ──► trailing-window clamp ──► 3 km clusters ──► per-fire text readout
                     ──► cache (~/fire_cache/fire_<NAME>.json)

HOME / WIFI   python3 firms_fetch.py fetch DRIFTLESS [--days 3]
ROAD          python3 firms_fetch.py cache DRIFTLESS      (offline: reads the cache, prints age)
ONE-OFF BOX   python3 firms_fetch.py fetch --bbox -88.9,45.9,-87.3,46.9 --name US41
```

The readout is JSON text you can paste into a chat. Each fire gives:

| field | meaning |
|---|---|
| centroid | lat and lon of the cluster |
| n_detections | number of detections in the cluster |
| frp_max_MW / frp_sum_MW | fire radiative power, the heat intensity |
| briK_max | brightness temperature in K |
| confidence | VIIRS confidence l / n / h, kept raw |
| latest_utc | time of the latest detection |
| night_detections | detections taken at night |
| spread_vec | centroid shift from the earliest UTC day to the latest; needs `--days` ≥ 2; VOID otherwise |

## Fail-closed states (Nexus rule 6)

```
DETECTIONS               sources answered; heat in the window
NO_DETECTIONS_IN_WINDOW  sources answered; zero detections. NOT "no fire"
NO_DATA                  NO_KEY · UPSTREAM_ERROR · NO_CACHE · CACHE_EXPIRED · NOT_CSV
                         read as unknown, never as low risk           (exit 3)
partial                  sources_failed lists any source that did not answer
```

FIRMS sends errors such as "Invalid MAP_KEY" as text or HTML, never as CSV. The June script parsed an error body to zero rows and printed "no active detections". This rebuild reads that case as NO_DATA.

## Scope (printed with every readout)

- These are satellite point detections, not fire perimeters.
- Each satellite passes about twice a day.
- Small, cool, low or cloud-covered fires are missed.
- Near-real-time latency is about 3 hours.
- It complements NIFC perimeter maps and what you see from the road. It replaces neither.
- It makes no parcel-level or regulatory determination.

## Lineage

| from | taken |
|---|---|
| 2026-06-01 chat design, firms_fetch.py for the operator kit (saved copy on a packed computer, UNKNOWN when recoverable) | region dict (unchanged), fetch-at-home / read-on-road, 3 km greedy clusters, centroid-drift spread vector, FRP and brightness |
| `JinnZ2/gods-eye-view-fork` @ 89ce98d, `src/data/firmsCsv.js` and the `firmsProxy` in `vite.config.js` | 3 VIIRS sources fetched one after another; fetch 2 days and clamp, because days=1 is the current UTC day; unpadded `acq_time`; categorical confidence; a non-CSV body means upstream failure; the key is never logged; 2 h forward clock slack |

Changes from June:
- The cache is one file per region with its fetch time. The June version keyed the cache by local date, so it missed after midnight.
- A missing FRP stays null. June wrote 0.
- `latest_utc` sorts by actual time. June compared unpadded strings ("45" > "1830").

## Key

You need a free MAP_KEY: https://firms.modaps.eosdis.nasa.gov/api/map_key/. Put it in the env var `FIRMS_MAP_KEY` or as one line in `~/.firms_key`. Without a key the result is NO_DATA / NO_KEY.

Attribution: data from NASA FIRMS (https://earthdata.nasa.gov/firms), part of NASA EOSDIS.

## Tests

```sh
python3 -m unittest discover -s tools/fire-heat-toolkit/tests -p 'test_*.py'
```
