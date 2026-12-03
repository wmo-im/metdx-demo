"""Shared pieces: the source (S3 or Azure), index reading with retries, run discovery, Icechunk config."""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import eccodes
import icechunk
import numpy as np
import obstore
import pandas as pd

import sources

BUCKET = sources.S3_BUCKET
REGION = sources.S3_REGION
# The source in use: $ECMWF_CUBE_SOURCE, default "azure"; build.py --source calls use_source().
SOURCE = os.environ.get("ECMWF_CUBE_SOURCE") or "azure"
if SOURCE not in sources.PREFIXES:
    raise SystemExit(f"ECMWF_CUBE_SOURCE={SOURCE!r}: use 'azure' or 's3'")
PREFIX = sources.PREFIXES[SOURCE]
STORE = sources.obstore_store(SOURCE)


def use_source(name):
    """Read indexes from, and write chunk references to, "s3" or "azure" (see sources.py)."""
    global SOURCE, PREFIX, STORE
    SOURCE, PREFIX, STORE = name, sources.PREFIXES[name], sources.obstore_store(name)

# every 3 h to 144 h, then every 6 h to 360 h; 06/18z runs stop at 144 h
LEAD_HOURS = list(range(0, 145, 3)) + list(range(150, 361, 6))
LEAD_INDEX = {h: i for i, h in enumerate(LEAD_HOURS)}
LONG_RUN_HOURS = {0, 12}


def file_key(run, step, kind, ext):
    return (f"{run:%Y%m%d}/{run:%H}z/ifs/0p1/oper/"
            f"{run:%Y%m%d%H}0000-{step}h-oper-fc-{kind}.{ext}")


def with_retries(fn, *args, tries=8, **kw):
    """The public S3 bucket answers bursts with SlowDown (503): back off and retry."""
    for i in range(tries):
        try:
            return fn(*args, **kw)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(min(30, 0.5 * 2 ** i))


def read_index(key):
    raw = bytes(with_retries(obstore.get, STORE, key).bytes())
    return [json.loads(line) for line in raw.decode().splitlines() if line.strip()]


def list_index_keys(run, kind):
    """{step_hours: key} of a run's .index files for kind 'pl' or 'sfc'."""
    prefix = f"{run:%Y%m%d}/{run:%H}z/ifs/0p1/oper/"
    out = {}
    for batch in with_retries(lambda: list(obstore.list(STORE, prefix=prefix))):
        for obj in batch:
            p = obj["path"]
            if p.endswith(f"-oper-fc-{kind}.index"):
                out[int(p.rsplit("/", 1)[-1].split("-")[1].removesuffix("h"))] = p
    return out


def complete_runs(start, end, kinds=("pl", "sfc"), workers=16):
    """Runs (6-hourly) between start and end whose every kind has all expected steps.
    Returns (runs, {kind: {run: {step: key}}}, skipped)."""
    candidates = list(pd.date_range(f"{start}T00", f"{end}T18", freq="6h"))
    with ThreadPoolExecutor(workers) as ex:
        listings = {k: dict(zip(candidates, ex.map(lambda r: list_index_keys(r, k), candidates)))
                    for k in kinds}
    runs, skipped = [], []
    for run in candidates:
        expected = len(LEAD_HOURS) if run.hour in LONG_RUN_HOURS else LEAD_INDEX[144] + 1
        if all(len(listings[k][run]) == expected for k in kinds):
            runs.append(run)
        elif any(listings[k][run] for k in kinds):
            skipped.append(run)
    return runs, listings, skipped


def read_indexes(jobs, workers=16):
    """jobs: iterable of index keys -> list of index entry lists, in order."""
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(read_index, jobs))


def param_meta(short_name, type_of_level=None):
    """Name, units, paramId and CF name from ecCodes' built-in parameter definitions.
    Short names can depend on the level type (gh is orography at the surface but geopotential
    height on pressure levels), so pass type_of_level, e.g. "isobaricInhPa"."""
    h = eccodes.codes_grib_new_from_samples("GRIB2")
    try:
        if type_of_level:
            eccodes.codes_set(h, "typeOfLevel", type_of_level)
            eccodes.codes_set(h, "level", 500)
        eccodes.codes_set(h, "shortName", short_name)
        meta = {k: eccodes.codes_get(h, k) for k in ("paramId", "name", "units", "cfName")}
    finally:
        eccodes.codes_release(h)
    attrs = {"long_name": meta["name"], "units": meta["units"], "ecmwf_short_name": short_name,
             "ecmwf_param_id": int(meta["paramId"])}
    if meta["cfName"] not in ("unknown", "", None):
        attrs["standard_name"] = meta["cfName"]
    return attrs


def codecs(short_name):
    """gribberish decodes whichever GRIB message a chunk holds; 'var' only matters for lat/lon."""
    return [{"name": "gribberish", "configuration": {"var": short_name}}]


def repo_config(max_concurrent_requests=8):
    """Icechunk config for writing a cube whose chunks are in the current SOURCE."""
    config = icechunk.RepositoryConfig.default()
    config.storage = icechunk.StorageSettings(retries=icechunk.StorageRetriesSettings(
        max_tries=12, initial_backoff_ms=500, max_backoff_ms=15000))
    config.max_concurrent_requests = max_concurrent_requests  # bursts trigger SlowDown
    config.set_virtual_chunk_container(sources.virtual_chunk_container(SOURCE))
    return config


def virtual_credentials():
    return icechunk.containers_credentials({PREFIX: sources.chunk_credentials(SOURCE)})


def chunk_arrays(grid):
    return dict(paths=np.full(grid, "", dtype=np.dtypes.StringDType()),
                offsets=np.zeros(grid, np.uint64), lengths=np.zeros(grid, np.uint64))
