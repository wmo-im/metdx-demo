# ECMWF IFS 0.1° oper: virtual cube

> **Not maintained.** This was built for the
> [INFCOM-4 SG-FIT side-event demo](../infcom4-sg-fit-side-event-2026-11-25.md) (Step 7) on
> 25 November 2026. The cube that was published for the demo is no longer maintained: build
> your own with the code here. It was tested then with the versions pinned in
> `requirements.txt`; ECMWF's open data, Microsoft's Planetary Computer and the libraries may
> change, so parts of it may stop working.

An analysis-ready, cloud-native view of the ECMWF open-data IFS 0.1° deterministic forecasts (stream `oper`), without copying the data. Every chunk of the cube is one GRIB2 message in ECMWF's open data, referenced in place. The cube holds only those references and metadata: about 9 MB for a week of runs (30 runs), against tens of terabytes if it were decoded to float32.

- **Format:** an [Icechunk](https://icechunk.io) repository (Zarr v3) with two groups, `pl` (pressure levels) and `sfc` (surface and single-level fields).
- **Data source:** by default the copy of ECMWF's open data on Microsoft's Planetary Computer (Azure); optionally ECMWF's bucket on AWS (see *Two sources: Azure and S3*).
- **Where the cube goes:** by default a local folder, `data/ifs-0p1-oper.icechunk` in this folder. It can also go in any S3-compatible bucket (AWS S3, Cloudflare R2, MinIO, …), and be published read-only on the web.
- **Coverage:** by default the complete runs of the last 7 days. Runs are 00, 06, 12 and 18z; 00/12z go to 360 h and 06/18z to 144 h. ECMWF's 0.1° open data starts on 21 October 2026.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/ecmwf-virtual-cube-architecture-dark.png">
  <img src="docs/ecmwf-virtual-cube-architecture.png" alt="Architecture: ECMWF publishes GRIB2 files and .index files to Azure Blob Storage on Microsoft Planetary Computer, which also runs a free SAS token API. The cube, an Icechunk repository holding only references, is in a Cloudflare R2 bucket. On the host computer, xarray opens it with open_cube(); Icechunk (1) reads the references from R2 over HTTPS, (2) gets a SAS token, and (3) reads GRIB2 byte ranges from Azure; gribberish decodes them. build.py reads the .index files from Azure and writes the references to R2 with the bucket's keys.">
</picture>

The diagram shows the setup used for the demo: the cube in a Cloudflare R2 bucket, read over HTTPS. Cloudflare R2 is one example of where a cube can go. By default `build.py` writes it to a local folder; any S3-compatible bucket works too (see *Configuration*). The `--r2` option in the diagram was replaced by `ECMWF_CUBE_STORE=s3://…`.

## Quick start: build it and read it on your own computer

You need Python 3.11 or later (tested with 3.13) and about 1 GB of disk for the packages. No accounts or keys: the Planetary Computer's read-only token is fetched automatically. From this folder (`docs/demo/ecmwf-virtual-cube` in a clone of [wmo-im/metdx-demo](https://github.com/wmo-im/metdx-demo)):

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt      # or: uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements.txt

.venv/bin/python build.py                      # the last 7 days of runs -> data/ifs-0p1-oper.icechunk (1-2 minutes)
.venv/bin/python smoke_test.py                 # open it, read London's 2 m temperature, draw a UK map
```

Then read it from Python:

```python
from ecmwf_cube import open_cube

pl = open_cube("pl")     # the cube at $ECMWF_CUBE_STORE, else data/ifs-0p1-oper.icechunk
sfc = open_cube("sfc")

t850 = pl["t"].sel(level=850).isel(init_time=-1)                            # latest run, all lead times
london = sfc["2t"].sel(latitude=51.5, longitude=-0.1, method="nearest").isel(init_time=-1).load()
```

or open `explore_cube.ipynb` (see *Notebook*). gribberish is required for reading: the chunks stay GRIB2-encoded, and it registers the zarr codec that decodes them.

To add new runs later (and drop runs older than the start date), run `./update.sh`, or `build.py --update --skip-unchanged`.

## Configuration

Everything is set with environment variables; the scripts' command-line options override them.

| Variable | Default | Meaning |
|---|---|---|
| `ECMWF_CUBE_STORE` | `data/ifs-0p1-oper.icechunk` in this folder | Where the cube is: a local path, `s3://bucket/prefix` in an S3-compatible bucket, or (for reading only) a published `https://` address. `build.py` writes here, and `open_cube`, the notebook and the other scripts read from here. |
| `ECMWF_CUBE_SOURCE` | `azure` | Where the GRIB2 files are read from when building: `azure` (Planetary Computer) or `s3` (AWS). Reading works with either. |
| `ECMWF_CUBE_START` | 7 days before the end date | First run date to include, `YYYY-MM-DD`. |
| `ECMWF_CUBE_END` | today (UTC) | Last run date to include. |
| `ECMWF_CUBE_KEEP_DAYS` | `7` | `cleanup.py`: history to keep after an update. |
| `ECMWF_CUBE_PUBLIC_URL` | none | The cube's public `https://` address, if you publish it (see *Publishing it*). |

For `s3://` stores, the credentials and endpoint come from the standard AWS variables:

| Variable | Meaning |
|---|---|
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` (`AWS_SESSION_TOKEN`) | Keys with write access to the bucket (read access, if you only read). |
| `AWS_ENDPOINT_URL` | For stores other than AWS, e.g. `https://<account-id>.r2.cloudflarestorage.com` for Cloudflare R2 or `http://localhost:9000` for a local MinIO. |
| `AWS_REGION` | The bucket's region on AWS. With `AWS_ENDPOINT_URL` set, the default is `auto`, as R2 expects. |
| `AWS_S3_FORCE_PATH_STYLE` | `true` for stores that need path-style URLs, such as MinIO. |

Keep keys out of git: put them in your shell's environment, a password manager, or a private file you `source`, never in this folder.

Examples:

```bash
ECMWF_CUBE_START=2026-11-20 .venv/bin/python build.py              # a longer history, locally

export ECMWF_CUBE_STORE=s3://my-bucket/ifs-0p1-oper               # in a Cloudflare R2 bucket
export AWS_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
export AWS_ACCESS_KEY_ID=… AWS_SECRET_ACCESS_KEY=…
./update.sh                                                        # build or update, clean up, check
```

## Reading it

`open_cube(group, repo=None)` opens a group as a lazy xarray Dataset. `repo` defaults to `ECMWF_CUBE_STORE` (else the local build); it can be a local path, `s3://bucket/prefix`, or a published `https://` address.

`open_cube` sets two things readers need:
- **Concurrency:** it caps requests at 8 at a time.
- **Retries:** it wraps the store so reads retry transient errors. ECMWF's S3 bucket answers bursts with `SlowDown` (503) and sometimes resets connections, and Icechunk's own retry settings don't cover virtual chunks.

Other options:
- `snapshot_id=` pins a commit, for reproducible reads.
- `max_concurrent_requests=` adjusts the request cap.
- `chunks={}` gives dask arrays.

## Two sources: Azure and S3

ECMWF publishes the same open-data files in two places, with identical `.index` files and byte offsets:

| Source | Location | Access |
|---|---|---|
| `azure` (default) | `az://ecmwf` on storage account `ai4edataeuwest` (Microsoft Planetary Computer, West Europe) | free read-only SAS token from the [Planetary Computer token API](https://planetarycomputer.microsoft.com/api/sas/v1/token/ai4edataeuwest/ecmwf), valid about an hour; fetched and renewed automatically |
| `s3` | `s3://ecmwf-forecasts` (AWS Open Data, Frankfurt) | anonymous |

ECMWF's own WIS2 notifications give the Azure copy as each file's `alternate` link.

`sources.py` holds both. For Azure, obstore (index reads) and Icechunk (chunk reads) both renew the SAS token before it expires, so long sessions keep working. The token is cached for an hour in `~/.cache/ecmwf-virtual-cube/` (owner-only), because the token API rate-limits anonymous callers.

**Azure is the default because S3 throttles.** In November 2026 the S3 bucket often answered bursts with `SlowDown`, and on some days refused almost every request; a single global field took anywhere from under a second to minutes. Over the same period the Azure copy read a single value in about 0.6 s and a whole global field in 0.4 s.

A cube's references name one source, because Icechunk ties each URL scheme to its kind of store, so a cube holds one source. To build from S3, use a separate store: `ECMWF_CUBE_SOURCE=s3 ECMWF_CUBE_STORE=data/ifs-0p1-oper-s3.icechunk .venv/bin/python build.py`. `build.py --update` refuses to mix sources in one cube.

## Publishing it

A cube in a bucket that is also readable on the web can be opened by anyone, read-only, with `open_cube(group, repo="https://…")`. Readers need only this folder's code and `requirements.txt`. For example, with Cloudflare R2: build into `s3://<bucket>/<prefix>` as above, turn on public access for the bucket (an `r2.dev` address or your own domain), and the cube's public address is `https://<public-host>/<prefix>`. Cloudflare rate-limits `r2.dev` addresses, so that suits a few users rather than heavy use; `show_refs.py --verify` keeps to 4 requests at a time and retries `429 Too Many Requests` for that reason.

Think before publishing: the bucket's owner pays for its storage and requests, and the data stays subject to ECMWF's licence (see *Licence and attribution*).

**Landing page.** A published cube's address is an Icechunk repository's base path, with its files under it (`…/repo`, `…/snapshots/…`), so on its own it answers 404 to a browser or link checker. With `ECMWF_CUBE_PUBLIC_URL` set, `landing.py` stores a small HTML page at exactly that key (no trailing slash) in the bucket: what the cube is, its runs, newest run and latest snapshot, a self-contained Python example for opening it (written for the default Azure source), and links to ECMWF's licence and the Icechunk spec. The page sits beside the repository's files, outside every folder Icechunk reads or garbage-collects. It's generated from the cube, so `update.sh` rebuilds it after each update, and `landing.py --check` confirms the public page matches the cube's current snapshot.

## Keeping it up to date

`update.sh` runs the whole chain on your computer, using the configuration above:

```bash
./update.sh                 # build or update, clean up (7 days), landing page if published, then check
./update.sh --help          # options: --force, --start YYYY-MM-DD, --keep-days N, --no-check
```

1. `build.py --update --skip-unchanged`: add any new complete runs, and drop runs before the start date, as one commit; stop in about a minute if nothing has changed. It creates the cube if there isn't one.
2. `cleanup.py`: after an update, delete history older than `ECMWF_CUBE_KEEP_DAYS` days (default 7).
3. `landing.py`: after an update, regenerate the landing page, if `ECMWF_CUBE_PUBLIC_URL` is set.
4. `smoke_test.py --no-map` (and `landing.py --check` if published): read the cube as a user would.

- **One commit per update:** readers see the old cube or the new one, never a mixture, and older snapshots stay available.
- **History:** each update writes a complete new set of manifests (a few MB). `cleanup.py` keeps every snapshot that was current at any time in the last `keep_days` days, always including the newest and the one it replaced, and deletes the rest with the files only they used. Icechunk's empty root snapshot is always kept. `cleanup.py --dry-run` shows what would be deleted.
- **Timing:** building or updating a week of runs (30) took about 1½ minutes to a local folder in December 2026; a few weeks of runs in a remote bucket took about 6 minutes from a computer in Europe. Each update rewrites every reference, so the time grows with the number of runs kept.
- Don't run two updates of the same cube at once.

## Building it with GitHub Actions

`github-workflow/update-cube.yml` is a workflow template that runs the same chain on GitHub, writing to an S3-compatible bucket. It isn't active in wmo-im/metdx-demo: GitHub runs workflows only from `.github/workflows/` at a repository's root. To use it:

1. Create a repository and copy the contents of this folder to its root (including `.gitignore`), then move the workflow into place:
   ```bash
   git clone https://github.com/wmo-im/metdx-demo.git
   mkdir my-ecmwf-cube && cp -R metdx-demo/docs/demo/ecmwf-virtual-cube/. my-ecmwf-cube/
   cd my-ecmwf-cube && mkdir -p .github/workflows && mv github-workflow/update-cube.yml .github/workflows/
   git init && git add . && git commit -m "ECMWF virtual cube"
   git remote add origin https://github.com/<you>/<repo>.git && git push -u origin main
   ```
2. Create a bucket and an access key with write access to it (for R2: an *Object Read & Write* API token limited to that bucket). Give the workflow its own key, so you can revoke it without affecting anything else.
3. In the repository, Settings → Secrets and variables → Actions:
   - **Secrets:** `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`
   - **Variables:** `ECMWF_CUBE_STORE` (`s3://<bucket>/<prefix>`), `AWS_ENDPOINT_URL` (not for AWS), optionally `AWS_REGION`, and `ECMWF_CUBE_PUBLIC_URL` if the bucket is published.
4. Run it from the Actions tab (*Update the virtual cube* → Run workflow), or:
   ```bash
   gh workflow run update-cube.yml                       # add new complete runs, if any
   gh workflow run update-cube.yml -f force=true         # rebuild and commit even if nothing is new
   gh workflow run update-cube.yml -f start=2026-11-20   # a longer history
   gh run watch                                          # follow it
   ```

- **Controls:** manual dispatch only (add a `schedule:` trigger to run it regularly), a read-only `GITHUB_TOKEN`, bucket keys passed only to the steps that write, actions pinned to commit SHAs, and one run at a time.
- **Speed:** GitHub's runners are usually in the US. Writing the cube's many small references to a bucket in Europe is several times slower than from a computer in Europe (in November 2026, about 30 minutes against 6½ for a cube of about 65 runs), and on a private repository those minutes count against the plan's allowance.
- `requirements-build.txt` holds just what the build and the check need.

## Notebook

`explore_cube.ipynb` is a worked example. Its first cell holds the settings:

```python
CUBE_STORE = None  # None: $ECMWF_CUBE_STORE if set, else the local build; or a path, s3://… or https://… address
PLACE = "Geneva"   # any place name: looked up with Open-Meteo's geocoding service (free, no key)
WHEN = "22:00"     # local time at PLACE: "22:00" means today; or a date and time, e.g. "2026-11-19 22:00"
```

The place name is sent to [Open-Meteo's geocoding API](https://open-meteo.com/en/docs/geocoding-api), which returns its coordinates and time zone; `WHEN` is local time there, converted to UTC (and rounded to the nearest forecast step if needed). The notebook picks the newest run in the cube covering that time, then shows: the cube's contents, a time series at the place around that time, a 2 m temperature map around it and a 500 hPa map, and, with rolodex, how the forecast for that moment changed from run to run. All the plots use earthkit-plots, and the data handling uses xarray and numpy (time zones with Python's `zoneinfo`). `WHEN` must fall within the runs the cube holds.

**In VS Code:** open this folder, open `explore_cube.ipynb`, and pick the kernel from `.venv` (*Select Kernel*, top right). `.vscode/settings.json` points VS Code at `.venv`. It needs the *Jupyter* extension (`ms-toolsai.jupyter`) and `ipykernel` in the venv (in `requirements.txt`). JupyterLab works too: `.venv/bin/pip install jupyterlab`, then `.venv/bin/jupyter lab`.

Please clear the notebook's outputs before committing changes to it.

## Forecast views with rolodex

The cube is a Forecast Model Run Collection (FMRC): `init_time` × `lead_time`, with CF `standard_name`s `forecast_reference_time` and `forecast_period`, and a `valid_time` coordinate (`standard_name: time`). [rolodex](https://github.com/dcherian/rolodex) finds the axes from those attributes, so it works on the cube as it is. It isn't on PyPI; `requirements.txt` installs it from GitHub at the commit tested.

```python
from rolodex.forecast import ForecastIndex, BestEstimate, ConstantOffset, ConstantForecast, ModelRun

sfc = open_cube("sfc")
f = sfc.drop_indexes(["init_time", "lead_time"]).set_xindex(
    ["init_time", "lead_time", "valid_time"], ForecastIndex)

f.sel(valid_time=BestEstimate())                 # each valid time from the latest run covering it
f.sel(valid_time=ConstantOffset("24h"))          # every run's +24 h forecast
f.sel(valid_time=ConstantForecast("2026-12-03")) # every run's forecast for one valid time
f.sel(valid_time=ModelRun("2026-12-01T00:00"))   # one complete run
```

Three things to watch:
- **Accumulated fields** (`tp`, `cp`, `ssr`, …) run from each run's start, so a BestEstimate of them drops back at every new run. Convert to per-interval amounts within each run first (`accumulation_over`), then build the view.
- **Max/min fields** (`mx2t`, `mn2t`, `10fg`) are missing at lead time 0. Use `BestEstimate(offset=1)` to skip each run's first step.
- **06z and 18z runs stop at 144 h,** so they're NaN in `ConstantOffset` beyond 144 h, in `ModelRun` after 144 h, and in `ConstantForecast` wherever the valid time is more than 144 h after their start.

## Checking a cube end to end

`smoke_test.py` opens a cube, re-reads a known value (London 2 m temperature, 2026-11-05 12z +24 h = 10.54 °C; skipped if the cube doesn't hold that run), reads a 48-hour London series from the newest run, and draws the UK and Ireland 2 m temperature map for the next 09:00 UTC with `plot_map.py` (saved in `plots/`). Each step reports PASS, FAIL or SKIP with its time, and the exit code is non-zero if any step fails.

```bash
.venv/bin/python smoke_test.py                       # $ECMWF_CUBE_STORE, else the local build
.venv/bin/python smoke_test.py --repo https://example.org/ifs-0p1-oper --no-map
```

```
PASS  open      4.2s  65 runs, 2026-10-21 00z .. 2026-11-06 00z; 48 sfc + 10 pl variables
PASS  known     0.7s  London 2t 2026-11-05 12z +24 h = 10.54 °C (expected 10.54)
PASS  fresh     1.4s  London 2t, run 2026-11-06 00z, 0-48 h: 4.9 .. 10.5 °C over 17 lead times
PASS  map       3.9s  read 2t for run 2026-11-06 00z +33 h in 0.7s; saved plots/smoke_2t_uk_20261107T0900.png
```

`validate_sfc.py` goes further: for every `sfc` variable, one chunk read through the cube must match ecCodes exactly (float32), and ecCodes confirms each message's identity and window (for example `mx2t` at +87 h is `mx2t3` over 84–87 h). It also checks that `lsm` is invariant.

## Seeing the chunk references

`show_refs.py` lists the GRIB2 file and byte range behind each chunk of a variable:

```bash
.venv/bin/python show_refs.py sfc 2t --lead 0 24 48 --verify
.venv/bin/python show_refs.py pl t --level 850 --lead 24 --verify
.venv/bin/python show_refs.py sfc msl --csv msl.csv     # the latest run, as CSV
```

```
chunk      init_time       lead_h  url                                                                        offset    length   param  verified
27/8/0/0   2026-12-02 12z  24      az://ecmwf/20261202/12z/ifs/0p1/oper/20261202120000-24h-oper-fc-sfc.grib2  87020569  1390078  2t     ok
```

Icechunk 2.3.1's Python API summarises manifests (`repo.inspect_snapshot`, `repo.inspect_manifest`) but doesn't list each reference's offset and length, so the script rebuilds them from the `.index` files, as `build.py` did. `--verify` then reads each chunk's first 16 bytes through the cube and checks they're a GRIB2 header of the referenced length, which confirms the manifest holds those references. It also handles merged fields (`mx2t` from `mx2t3`/`mx2t6`), soil layers (`--soil-layer`) and invariant fields (`lsm`, `z`).

## Layout

Both groups share these coordinates:

| Coordinate | Meaning |
|---|---|
| `init_time` | Forecast start (run) time: 00, 06, 12, 18z. Each new run is appended along this. |
| `lead_time` | Time since `init_time`: 0–144 h every 3 h, then 150–360 h every 6 h (85 values). 06/18z runs have no data after 144 h (NaN). |
| `valid_time` | `init_time + lead_time`, as a 2D coordinate. |
| `latitude` | 90 to −90 in steps of 0.1° (1801). |
| `longitude` | −180 to 179.9 in steps of 0.1° (3600). ECMWF's grid starts at 180°E, so it's labelled −180..179.9; the data isn't reordered. |

One chunk is one global field (1801 × 3600). Values are declared float32.

### `pl`: pressure levels

`d gh q r t u v vo w z` (ECMWF short names) on `init_time × lead_time × level × latitude × longitude`. `level` is in hPa: 10, 50, 100, 150, 200, 250, 300, 400, 500, 600, 700, 850, 925 and 1000.

### `sfc`: surface and single-level fields

| Kind | Variables | Notes |
|---|---|---|
| Instantaneous | `2t 2d 10u 10v 100u 100v msl sp skt tcc lcc mcc hcc tcw tcwv tclw tciw tcrw sd rsn asn sithick zos mucape tprate sve svn ptype` | The height is part of the name (`2t` is at 2 m), as in ECMWF's naming. `ptype` has `flag_values`/`flag_meanings` from WMO code table 4.201. |
| Accumulated | `tp cp sf ro ssr ssrd str strd ttr ewss nsss` | Accumulated from `init_time` to `valid_time`, zero at lead time 0. For per-interval amounts, take differences: `accumulation_over(sfc["tp"])`. |
| Max/min over a window | `mx2t mn2t 10fg` | Merged from ECMWF's window-specific fields. `10fg` covers the **last 1 h** up to 90 h, 3 h up to 144 h (`10fg3`), then 6 h. `mx2t`/`mn2t` cover 3 h up to 144 h (`mx2t3`/`mn2t3`), then 6 h (`mx2t6`/`mn2t6`). The window length is in the coordinates `window_10fg` and `window_2t`. These are missing at lead time 0, where ECMWF's messages are placeholders. |
| Soil | `sot`, `vsw` | An extra `soil_layer` dimension (1–4), with `soil_depth_top`/`soil_depth_bottom` of 0–7, 7–28, 28–100 and 100–289 cm. |
| Static | `z` (surface geopotential, i.e. orography), `sdor`, `slor`, `lsm` | `latitude × longitude` only, taken from one run's step 0. `lsm` was checked to be identical across runs and steps. |

Variable names are ECMWF short names, so names starting with a digit need `sfc["2t"]` rather than `sfc.2t`. Each variable's attributes have a readable `long_name`, `units`, `ecmwf_short_name`, `ecmwf_param_id` and, where one exists, a CF `standard_name`.

xarray attaches `window_10fg` and `window_2t` to every `sfc` variable, because they run along `lead_time`. They only describe `10fg`, `mx2t` and `mn2t`.

## How it's built

`build.py` (with `common.py` and `sources.py`) builds both groups:

1. **Find complete runs:** list the source's folders between the start and end dates, and keep runs with every expected step file.
2. **Read the `.index` sidecars:** one request per step file. They give each message's parameter, level, step, byte offset and length, which is all a chunk reference needs.
3. **Build the cube:** ChunkManifests are built from those offsets, with metadata from ecCodes' built-in parameter definitions. It's written to Icechunk with VirtualiZarr, as one commit.

Only `.index` files are read during the build, never GRIB data. Each update rebuilds every reference (appending only new runs would be faster, but isn't implemented).

### Why not gribberish's own metadata

VirtualiZarr's GRIB parser (`GribberishParser`, from gribberish 1.9.0) can index these files from their `.index` sidecars. Its decoding is exact. **But its parameter tables misidentify many ECMWF surface fields**, for example:

| ECMWF field | gribberish's name |
|---|---|
| `tp` | `cfrzr` |
| `cp` | `csnow` |
| `lcc` | `cwork` |
| `ro` | `wilt` |

It also drops some messages (`mcc`, `hcc`, `tcrw`, `sve`, and some soil layers). So the cube uses gribberish only as the decoder: its codec ignores the variable name except for latitude and longitude. All names and metadata come from the index files and ecCodes.

## Files

| File | What it does |
|---|---|
| `build.py` | Builds or updates the cube. |
| `common.py`, `sources.py` | Shared code: runs and index files, the two data sources, where the cube is stored. |
| `ecmwf_cube.py` | `open_cube` / `open_repo` for readers. |
| `update.sh` | Build or update, clean up, landing page, check: the whole chain. |
| `cleanup.py` | Deletes old history. |
| `landing.py` | The landing page for a published cube. |
| `smoke_test.py`, `plot_map.py` | End-to-end check, and a regional map of one field. |
| `show_refs.py`, `validate_sfc.py` | The chunk references behind a variable; a check of every `sfc` variable against ecCodes. |
| `explore_cube.ipynb` | The worked example notebook. |
| `github-workflow/update-cube.yml` | GitHub Actions template. |

## Licence and attribution

The code in this folder is licensed under the [Apache License 2.0](LICENSE).

The data are ECMWF open data, licensed under CC-BY-4.0 and subject to the [ECMWF Terms of Use](https://apps.ecmwf.int/datasets/licences/general/). Data © ECMWF. The cube references the data in place and holds none of it. This is a demo prototype; it isn't produced, endorsed or supported by ECMWF, Microsoft or WMO.
