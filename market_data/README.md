# Market data and dashboard guide

## Project layout

| Location | Purpose |
| --- | --- |
| `main.py`, `dashboard.py`, `dashboard_components/` | Main dashboard and chart components |
| `seac_experiment.py`, `seac_experiment_assets/` | Experimental rolling statistics, port 8057 |
| `alerts_dashboard.py`, `alerts_dashboard_assets/` | Simple visual live-price alerts, port 8061 |
| `market_data/` | Production data access, resolvers, live manager and historical imports |
| `API/` | QH REST API client, authentication, cache and endpoint wrappers |
| `diagnostics/` | Optional API chart comparison and standalone direct-feed tester |
| `tests/` | Current regression checks; run manually |
| `archive/` | Retired live bridge, original structure lab and historical tests |
| `data/` | Master database, saved contract catalogue and other local data |
| `analysis/` | Shared chart calculations using the common data client |
| `Tools/` | Separate tools repository; unchanged |

Archived files are retained for reference, with their original imports and paths.
They are not maintained runnable entry points. The previous detailed README is
saved as `archive/legacy_live/previous_market_data_README.md`. Do not run archived
live servers alongside the production manager.

## Python environment and OneDrive backup

The project stays in OneDrive, while the Python environment is stored outside
OneDrive. Run commands below in PowerShell.

| Item | Current path |
| --- | --- |
| Project root (code and data) | `C:\Users\aashutosh.gandhi\OneDrive - hertshtengroup.com\Desktop\Aashutosh\V2` |
| Virtual environment | `C:\Users\aashutosh.gandhi\.venvs\V2` |
| Python executable | `C:\Users\aashutosh.gandhi\.venvs\V2\Scripts\python.exe` |
| Activation script | `C:\Users\aashutosh.gandhi\.venvs\V2\Scripts\Activate.ps1` |
| Saved package versions | `requirements-recovery.txt` in the project root |
| General dependency list | `requirments.txt` in the project root (existing spelling) |

### Activate for daily use

Open a terminal and run:

```powershell
Set-Location "C:\Users\aashutosh.gandhi\OneDrive - hertshtengroup.com\Desktop\Aashutosh\V2"
& "$env:USERPROFILE\.venvs\V2\Scripts\Activate.ps1"
python -c "import sys; print(sys.executable)"
```

The printed path should be the external Python executable listed above. Activate
the environment in each new terminal. The prompt may show `(V2)`. To leave it,
run `deactivate`. The old project-local `.venv` is no longer the environment to use.

If PowerShell blocks activation, use the executable directly; activation is optional:

```powershell
& "$env:USERPROFILE\.venvs\V2\Scripts\python.exe" main.py
```

In VS Code, press **Ctrl+Shift+P**, choose **Python: Select Interpreter**, then
**Enter interpreter path**, and select the external executable above. Close old
terminals and open new ones; verify the interpreter with the command above.

### Recreate the environment when needed

For a new or replacement environment, run these from the project root. Use a new
environment directory rather than copying an existing environment or installing
over a damaged one. The Python 3.14 command below uses this machine's base install.

```powershell
& "C:\Program Files\Python314\python.exe" -m venv "$env:USERPROFILE\.venvs\V2"
& "$env:USERPROFILE\.venvs\V2\Scripts\python.exe" -m pip install --upgrade pip
& "$env:USERPROFILE\.venvs\V2\Scripts\python.exe" -m pip install -r .\requirements-recovery.txt
& "$env:USERPROFILE\.venvs\V2\Scripts\python.exe" -c "import numpy, pandas, duckdb, pydantic; print('Imports OK')"
& "$env:USERPROFILE\.venvs\V2\Scripts\python.exe" -m pip check
```

`requirements-recovery.txt` preserves the previous environment's package versions;
it is a recovery snapshot, not a guarantee that every package is required. If a
pinned version cannot be downloaded, inspect the pip error before proceeding.
`requirments.txt` is the general dependency list without the same exact version pins.

After intentional dependency changes, save a new snapshot from the working
environment, with the project root as the current directory:

```powershell
& "$env:USERPROFILE\.venvs\V2\Scripts\python.exe" -m pip freeze | Out-File -Encoding utf8 requirements-recovery.txt
```

Keep OneDrive backup enabled for the project and its dependency lists. The external
environment is recreated from those lists and does not need OneDrive backup. Keep
the old `.venv` until both programs work with the new environment; then it can be
removed. Do not move or copy it into the new environment.

## Run the current system

Run commands from the project root, using a separate terminal for each process.
Activate the external environment in each terminal as described above. All `python`
commands below assume that environment is active.
Start exactly one shared manager:

```powershell
python -B -m market_data.live_server
```

Its quote API and subscription monitor are at **http://127.0.0.1:8071**.
Use `market_data.live_server` as the single service startup command; the redundant
`live_service.py` launcher has been removed.
The single-instance lock prevents duplicate managers using its registry.

Then start whichever dashboards you need:

| Dashboard | Command after `python -B` | Port |
| --- | --- | --- |
| Main | `main.py` | 8050 |
| SEAC experiment | `seac_experiment.py` | 8057 |
| Live price alerts | `alerts_dashboard.py` | 8061 |
| Live structure watchlist | `-m market_data.live_dashboard` | 8070 |

8057's latest-year daily candles use stored minute observations. They retain
only prices inside each day's inclusive 10th-90th percentile range before
calculating OHLC. Open/close use the first/last retained observations; prices
are removed, not clipped. Empty filtered days are omitted. These are minute
observation candles rather than trade-level OHLC.

Restart running dashboards after this cleanup. The old
`python -m structure_lab.dashboard` command is replaced by
`python -m market_data.live_dashboard`.

Optional diagnostics:

```powershell
python -B -m diagnostics.api_dashboard
python -B -m diagnostics.standalone_live_quote_tester
```

The API chart tester uses **8058**, avoiding the SEAC experiment's 8057 port.
The standalone quote tester uses **8059** and explicitly opens its own direct
streamer connections when Subscribe is clicked. It is independent of the shared
manager. Its saved catalogue remains in `data/`; nothing is fetched on startup.
For QH login, endpoint probes and dependencies, see `API/README.md`.

## Live price alerts (8061)

Keep the shared live manager running, then start the alerts dashboard in a second
terminal from the project root:

```powershell
& "$env:USERPROFILE\.venvs\V2\Scripts\python.exe" alerts_dashboard.py
```

Open **http://127.0.0.1:8061**. Choose a product, then click a month in the
horizontal contract bar to open its small editor. Select the structure (Spread,
Fly, Defly, or individual Leg) and quantity there. Hover over either control and
scroll the mouse wheel to change it: up increases the quantity or advances the
structure; down decreases it or goes back. Dropdown selection and typing a
quantity also work. New structures use adjacent months; there is no spacing control.

The backend worker polls live quotes, calculates every alert and triggers Windows
audio independently of the browser. After saving, alerts remain active with the
tab inactive or closed. Keep `alerts_dashboard.py` and `market_data.live_server`
running, and keep this computer awake. Closing the Python process stops monitoring.
The page only displays the worker's latest results and sends edits/preferences.
The bar starts at the first unexpired month from the
expiry calendar and offers 48 months; CL-CO uses common unexpired months.
Product, target, condition and Add alert share one compact desktop row. Alerts
use three compact columns on desktop, two on narrower screens and one on phones.
Each alert keeps its contract codes and adds a plain-language label with month
names, year and structure, such as **1 Apr 2027 defly** or
**1 Mar 2027 fly − 1 May 2027 fly**. Saved builder constructions are preserved;
older raw expressions are described using an exact equivalent structure.

Adding the same product, net contract structure and condition updates its target
instead of adding a duplicate. The existing mute setting is preserved. At/above
and at/below remain separate alerts. This applies to saves from both 8061 and 8057,
including equivalent structures written with different contract notation.

Use **Search** to filter by product, contract code, month name or readable
structure. Symbol searches are case-insensitive and match the product exactly:
`CL`, `CO`, `CL-CO`, `G`, `NG`, `HO` and `RB`. For example, `cl march fly` filters
CL March flies; `cl, ng` includes either product. Contract codes such as `G27`
still search contract months rather than product G.
Click **Sort closest to target** to arrange alerts by the absolute
midpoint-to-target gap, including already-reached alerts. Quotes that have never
been available sort last. This is the only sort control. The resulting order
stays fixed through price/target changes and searches until you click the button
again; new alerts append at the end. The order survives refreshes in the current
tab. Filtering only changes the display: every alert keeps monitoring and can
still sound.
The expression is built automatically without typing contract codes. For example,
click Z26 and choose Fly to build `Z26-2*F27+G27`.

Multiple month selections combine into one alert. Click a populated month to edit
its quantity/structure, click its month label to clear that selection, or use
**Clear selection** to reset the bar. Negative counts reverse a selected structure.
Click outside the popup, press Escape, or use its close button to dismiss it;
changes are applied immediately and remain selected after closing the editor.
Enter the target, choose **At / above** or **At / below**, and click **Add alert**.
Every alert uses the live midpoint `(bid + ask) / 2`; there is no price-basis selector. Use CL-CO
for CL minus CO. Individual legs must combine into a zero-net structure: outright
alerts are not supported by the shared live manager. **Edit** restores selections
into the bar, including alerts previously created by typing a contract expression.

On 8057, select a structure and click **Add alert**. A small form opens on the
same page: enter the target and condition, then click **Save alert**. The alert
is saved directly without navigation, and an open 8061 dashboard updates
automatically. Clicking an alert's product/contract link opens 8057 and automatically
plots that structure. Keep both dashboard processes running on their default
ports (8057 and 8061). The 8061 process must be running for a direct save; its page
does not need to be open. Saves and links retain the browser's hostname so existing
local alerts remain available. A failed save shows an error on 8057.

The backend checks quotes every three seconds. An open dashboard refreshes its
display every three seconds; browser throttling affects only the display.
Each alert has a solid
colour box showing the current midpoint and distance in ticks. One alert tick is
**0.01 price units** for every product. Green means within one tick of the target;
yellow means more than one and up to two ticks away; red means more than two
ticks away. At the target or better, the green indicator blinks. Above/below
conditions include equality. When the price is better than the target, the box
shows how many ticks better it is, using the selected above/below condition.
The blink stops as soon as the condition is no longer
met. Browsers with reduced-motion enabled show a steady highlighted indicator.
If a fresh complete quote is unavailable, the last valid midpoint continues in
the normal live display, including colours, tick distances, blinking and alarm
calculations. No stale label or timestamp is displayed. A fresh complete quote
replaces it automatically. The last-price cache survives backend restarts.
Before the first valid quote, the price remains empty and grey. Historical
prices never substitute for a missing live quote.
Sound defaults to **on** beside Your alerts. On Windows, the local Python server
plays the bells through Windows audio, so no browser click or autoplay permission
is required. The backend owns all sound decisions and playback; the page's Sound
button changes the backend setting. Sound starts enabled for a new store and
remembers deliberate global mute/unmute changes across page loads and restarts.
Click **Sound off** to re-enable sound and hear a test bell. Native playback
requires Windows audio on the computer running the Python server.
A single bell plays when the price is **strictly less than 0.5 tick away**;
three bells play only at a **better price than the target**, using the selected
above/below condition. An exact target match stays in the one-sound range.
Each sound plays once when entering its band and re-arms
after moving out of that band. A jump directly into the closest band plays only
three bells. Alerts without any available or retained price stay silent. Simultaneous alerts share the
strongest sound. Click **Sound on**
to mute the backend globally. Individual alert mute settings stay saved.
Background tab throttling and closing the page do not delay backend checks or
sounds. There are no email or OS toast notifications.

Each alert also has its own **Mute / Unmute** button. Muting silences only that
alert; live prices, colours and blinking continue. Individual mute settings are
saved with the alerts on the backend and survive refreshes, restarts and edits.
The main Sound switch must also be on to hear any unmuted alert. Unmuting does
not replay its current band; it sounds on the next entry into a proximity band.

Adjust the target directly on an alert, without reopening its contract editor.
Hover over a target and scroll to change it by **0.01** per wheel event; keyboard
Up/Down arrows do the same. This also works on the new-alert target field. There
are no plus/minus stepper buttons on price fields. Adjust existing targets freely
by scrolling, arrow keys or typing: these are drafts, preserved during live
refreshes, without a popup on each tick. Click **Apply**, then confirm the final
price. The alert keeps using its saved target until you confirm. Cancelling
restores the saved target. Target changes saved through **Edit** also require
confirmation when clicking **Save changes**.
Price inputs preserve typing while live indicators
continue updating. Confirmed changes persist on the backend with the alert.
Old Bid/Ask preferences now use the midpoint too.

Up to 64 alerts are saved in **`data/price_alerts.sqlite3`**, separately from the
market database. This stores alert settings, mute preferences, previous prices
and alarm state. Clients connected to this backend share the same alerts.
After upgrading, open 8061 once in the browser/address that held your old alerts
to import them automatically. A browser backup is retained under
`alerts-before-backend-migration`. Import runs once per browser and does not
overwrite newer server settings or restore deleted alerts. After that first
import, no tab needs to stay open. The browser retains only a settings mirror and
UI preferences such as drafts and manual display order.

Source: `alerts_dashboard.py`, `dashboard_components/alert_backend.py`,
`dashboard_components/price_alerts.py` and `dashboard_components/alert_audio.py`.

## SEAC day counting

On 8057, **Open in 8050** opens the currently selected product and exact structure
in a new tab in the main dashboard's chart popup. Pending month-editor changes
are included. Keep `main.py` running on its default port 8050. Structures absent
from the main dashboard's table open as temporary chart selections; the table,
saved settings and contract universe are not changed. Historical analysis uses
the main dashboard's saved year count for that product (four years by default).
Missing historical coverage shows a no-data message; it is not downloaded or
filled automatically.

On 8057, enabling **Zero base** shows a yellow vertical reference line, initially
at today's expiry-axis position. Drag it horizontally, or use the mouse wheel
while pointing at the line to move one weekday per step. Each displayed year
subtracts its nearest observed settlement within the plotted window; ties use
the earlier day. Candles, live markers, bid/ask bands and statistics use the same
year-specific baseline. Moving the line updates the chart without pressing Plot
and does not apply unsaved contract edits. Turning Zero base off restores prices.

The main dashboard (`main.py`, port 8050) uses `analysis/seasonality.py` to
combine SEAC settlements for the selected legs and align each contract year to
expiry. Its axis uses Monday-Friday counts (`numpy.busday_count`), including
unfinished contract years.

Port 8057 also uses weekdays for settlement lines, daily minute candles, live
markers, the today-relative window and rolling-statistics
windows. Saturday/Sunday observations are excluded from its settlement and candle
series. Friday to Monday advances one axis day. Weekday exchange holidays still
count; this is not an exchange-specific trading calendar. The latest-year rolling
statistics continue to exclude the day being evaluated.

On 8057, **Today ± weekdays** sets the same number of weekdays before and after
today (default 90, range 1–2000). Press **Plot** to apply it to the settlement
lines, minute candles, live markers and chart limits. Settlement lines start
visible. Other SD and Latest SD bands start hidden; use their controls or legend
entries to show them. Other-years rolling mean, rolling historical P5–P95 and
held-out historical zones start hidden; click their legend entries to show them.
The scoring cards and score calculations have been removed from 8057.

## Data flow

Live books are keyed by the stream payload's `instrumentId`, validated against
the active subscription's requested IDs. The subscription item name can differ
from the payload ID; it must not determine which contract receives a price.
Updates with missing, invalid or unrequested payload IDs are discarded. Published
book details retain `instrument_id` and `source_item` for diagnosis. This routing
also applies to the live minute recorder. Restart the live manager after changing
feed code; it cannot repair previously recorded prices automatically.

Dashboards send complete structures through `DataClient` in `data_client.py`:

- `seac_resolver.py` reconstructs aligned settlement histories.
- `minute_resolver.py` finds available stored spread recipes and returns minute
  prices or candles. Missing observations remain missing.
- `live_resolver.py` requests shared published quotes from the HTTP manager.

`structure_parser.py` parses named structures and converts legacy expressions.
`workflow_client.py` contains shared dashboard batching, session windows,
minute-history helpers and compatibility calls to the common data client.
The minute resolver drops isolated spike minutes after combining all required legs
and before generating candles. It uses the same local jump-and-reversal rule as
`clean_minute_spikes`, but removes flagged observations instead of replacing them.
This read-time heuristic leaves database prices unchanged. The response reports
`diagnostics.dropped_spikes` (also `normalized_spikes` for compatibility); callers can request `normalize_spikes=False` to
inspect unmodified minute observations. It can suppress genuine short reversals
and does not remove sustained distortions or all multi-minute anomalies.
8057's daily candles use fetched minute prices. Existing live-recorded points
use the next fetched price for the same instrument, retaining the stored live
value if no next fetched price exists. The standalone database cleanup script
remains an explicit replacement tool; the extractor's drop rule never deletes
stored rows.
`analysis/seasonality.py`, `analysis/forward_curve.py` and `analysis/rollover.py`
now request complete structures themselves while retaining chart/calendar logic.
Their duplicate `market_data/structure_*` adapter classes have been removed;
dashboards import these analysis classes directly. Live prices always come from
the shared manager; these classes do not reconstruct live prices from outrights
or substitute stored minute observations for a live quote.

The live manager stores **one normalized structure, one calculation stream and
one published quote per unique structure**. Dashboard ownership is not tracked.
Every registration or quote read renews its expiry to 8 hours from that demand.
Monitor/status reads do not renew it. Closing a dashboard or removing a selection
leaves its shared quote until inactivity expiry. Required TT IDs are deduplicated
across all structures and removed only when no active structure needs them.

`live_resolver.py` contains live component recipes and the HTTP quote client;
`quote_catalogue.py` indexes saved candidate IDs;
`live_request_store.py` maintains temporary shared demand;
`live_manager.py` resolves subscription requirements, coordinates shared
subscriptions and publishes results; `live_feed.py` handles the streamer;
`live_pricing.py` calculates fallback prices and optimizes bid/ask sides;
`live_server.py` serves HTTP quotes and the monitor.
Chart refresh helpers live in `dashboard_components/chart_updates.py`.
Quote callers requesting `include_recipes` receive a compact breakdown of
signed quoted components, book side and component price used.

The manager also publishes `alternatives`: unranked exact constructions, each
with paired bid/ask, midpoint, sizes, component IDs/names/weights and side timestamps.
The same component quantities are used for both sides of each construction.
Request `include_alternatives: true` on `POST /quotes` for compact responses,
or call `DataClient.live(structure, include_alternatives=True)` (also supported
by `live_many`). Full responses include the list automatically.
Routes cover direct, named (such as quoted flies) and spread reconstructions,
plus mixes discovered by the existing search. Exact recipes are deduplicated;
enumeration is capped at 64 combinations per route and reports
`alternatives_truncated`. The list is not an exhaustive search of every possible mix.
Existing single-quote fields remain for compatibility with other dashboards.

On 8057, blue and yellow bands show the minimum-to-maximum available bid and ask
separately, with price labels and construction details on hover. A band can span
different constructions; its endpoints are not one paired quote. A single value
collapses the band to a line. Empty/stale alternatives hide the corresponding band.
The existing reference midpoint still supplies the current-year observation and
rolling statistics. Range endpoints are not inserted as historical observations.

Available prices are published even when best-side optimization is unconfirmed.
`average`/`mid` is `(bid + ask) / 2`. Timestamps reflect the oldest received
component used, not the recalculation time. Outright live subscriptions are
intentionally unsupported. Subscription changes reuse streamer sessions.

## Configuration and stored data

`market_data/config.py` contains `LIVE_MANAGER_URL`, the database path and import
product filters. Restart processes after changing configuration.
The retired `live_subscription_config.json` is now under `archive/legacy_live/`;
it does not control the demand-driven manager.

The master remains `data/master_database.duckdb`. Shared live requests use
`market_data/runtime/structure_requests.sqlite3`. The manager also records actual
post-snapshot updates of directly quoted calendar spreads: the last valid bid/ask
midpoint received within each UTC minute, without forward-filling quiet minutes.
Only subscribed spreads for the retained products are recorded; flies, boxes and
dashboard-computed alternatives are not written as calendar-spread observations.
No extra subscriptions or outright prices are needed.

The durable buffer is `data/live_minute_buffer.sqlite3`, using a new
`quoted_minute_closes` table. Older outright-buffer rows are left untouched.
The recorder is implemented in `live_request_store.py`, alongside the temporary
live storage, and starts/stops with the manager. It flushes memory to SQLite each
second, then publishes completed minutes every **10 minutes** by default.
`LIVE_MINUTE_PUBLISH_SECONDS` in `config.py` controls that interval (minimum 60s).
Publication copies the master, takes the same writer lock used by `watch.py`,
registers retained-product spread instruments and atomically replaces the master.
Dashboards see these points after publication, not immediately on receipt.

After each successful minute import, `watch.py` also replaces remaining
live-recorded values in the master database with the next fetched price for
the same instrument, keeping the stored value when no next fetched price exists.
Only existing live-recorded rows are filled; absent timestamps are not created.
If an instrument has no fetched price, its provisional value is left unchanged.
The fill runs on the import's temporary database before atomic publication.
Filled rows retain their `live_spread_keys` markers so future imports revisit
and replace estimates with exact fetched observations.

`live_spread_keys` marks these observations as provisional. Live recording never
overwrites imported historical values. The existing `watch.py` importer includes
the provisional period in its overlap, replaces matching points with downloaded
history and removes their provisional keys. If the importer holds the writer lock
or publication fails, buffered closes stay queued for retry. The buffer is
acknowledged only after successful publication (or when history already has the
points). Quote midpoints are provisional observations, not executed trade prices.
The 8071 monitor and `/status` show received/queued counts, publication time,
published point count and recorder errors. Credentials remain in memory and `.env` stays local.
The quoted contract catalogue remains
`data/quoted_live_probe_full_20261029_131318.json`.

Historical imports retain CL, CO, G, HO, NG and RB, with minute aliases LCO and
LGO, plus the retained WTCL-LCO intermarket spread. Import filters are in
`config.py`. `database.py`, `spreads.py`, `settlements.py` and `sync.py` handle
storage/imports; `queries.py` and `reader_snapshots.py` handle dashboard reads;
`publication.py` handles locking and publication.

The existing historical updater command is unchanged:

```powershell
python -B -m market_data.watch
```

It is separate from the live manager. `diagnostics.cleanup_database` is an
explicit master-data maintenance tool, not part of source cleanup or normal
startup. The old `market_data.cleanup` command has been replaced by that module.

To clear only the trailing seven days of minute data, stop the live manager and
any running updater first. Preview the UTC window and affected row counts, then apply:

```powershell
python -B -m market_data.clear_recent_minutes --days 7
python -B -m market_data.clear_recent_minutes --days 7 --apply
python -B -m market_data.watch
```

Cleanup removes minute prices, their live-source markers and buffered live closes
in that window. It backs up the master database and SQLite buffer before changing
them. Older minutes and SEAC settlements are preserved. The window ends just after
the current UTC minute; preview and apply each calculate their own window. Run the
normal updater to refill available fetched history, then restart the live manager
and dashboards. The updater refreshes SEAC normally without clearing it. Download
sources may not cover every deleted live observation. Keep backups until verified.

To replace both stored minute and SEAC history with a fresh source download, stop
the live manager, other writers and dashboards first, then run:

```powershell
python -B -m market_data.watch --rebuild
```

This imports all history currently provided by the source endpoints into a fresh
database. It does not retain old rows (including live-recorded minute rows) that
are absent from those downloads. The current master remains in place during the
import; both datasets must contain rows before publication. A
`data/master_database.before_rebuild_*.duckdb` backup is created before replacing
the master. Failed downloads/imports leave the current master unchanged. Restart
the dashboards after completion. This does not reset the live recorder's separate
SQLite buffer or change incoming live quotes; buffered minutes may be published
when the live manager is restarted.

For a one-time repair of fetched minute data for the last two calendar months:

```powershell
python -B -m market_data.force_refresh_minutes
```

This runs once and exits. It downloads spread history and force-overwrites every
matching valid minute price in the selected UTC window, ignoring the usual
incremental cutoff. New observations are added and matching provisional markers
are removed. Unmatched observations and settlements are retained; this repair
does not run gap filling. A `master_database.before_minute_refresh_*.duckdb` backup
is saved beside the master before changes. The updated copy is published atomically
under the shared writer lock. Progress is saved to `data/force_refresh_minutes.log`.

To replace isolated minute spikes in the last two calendar months, preview first:

```powershell
python -B -m market_data.clean_minute_spikes
```

The preview writes `data/minute_spike_corrections_*.csv` with original and proposed
prices. Apply the same detection rule with:

```powershell
python -B -m market_data.clean_minute_spikes --apply
```

This is a heuristic, not proof that a market observation is wrong. It flags a
single observation more than eight robust deviations (and at least five ticks)
from its local median, with a jump and reversal between neighboring observations
no more than two minutes away. It replaces flagged values with the next observed
price of the same instrument. It leaves sustained moves, session gaps and
source markers unchanged. Apply creates a `before_spike_cleanup` database backup,
records every proposed correction in a CSV, and atomically publishes the updated
copy. This does not run automatically in `watch.py`; a future re-fetch may restore
the source prices. Large structure values caused by differences across otherwise
smooth component series may not be flagged by this per-instrument cleanup.

## Manual verification

No tests, dashboards, application imports or database queries were run by the
coding agent during this cleanup. With the manager running, use:

```powershell
python -B -m diagnostics.manual_check --structure "CL X27 1MS" --structure "CO X27 1MS"
```

Open two dashboards and request the same structure: the 8071 monitor should show
one row. Change one dashboard selection and confirm the other still updates.
Check the main curve, SEAC live marker, minute candles and price alerts.
Missing historical coverage remains an explicit no-data result. Archived tests
refer to retired interfaces and are excluded from the current `tests/` folder.
