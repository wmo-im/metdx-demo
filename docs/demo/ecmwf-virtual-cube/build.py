"""Build the ECMWF IFS 0.1° oper virtual cube: one Icechunk repo, groups `pl` and `sfc`.

Every chunk is one GRIB2 message in ECMWF's open data, on Microsoft's Planetary Computer (az://ecmwf,
the default) or on AWS (s3://ecmwf-forecasts, --source s3), referenced in place (see sources.py). References come
from the .index sidecars (one request per step file); names come from the index (ECMWF short
names) and descriptions from ecCodes' parameter definitions. gribberish is only the decoder.

pl:  <param>(init_time, lead_time, level, latitude, longitude)
sfc: instantaneous and accumulated fields (init_time, lead_time, latitude, longitude);
     sot/vsw with a soil_layer dimension; mx2t/mn2t/10fg merged across ECMWF's changing
     windows, with window_* coordinates; z/sdor/slor/lsm as static (latitude, longitude).

Configuration: environment variables (command-line options override them)
  ECMWF_CUBE_STORE   where to write the cube: a local path (default: data/ifs-0p1-oper.icechunk
                     next to this script) or s3://bucket/prefix in any S3-compatible bucket
                     (credentials from the AWS_* variables: see sources.py)
  ECMWF_CUBE_SOURCE  where the GRIB2 files are read from: azure (default) or s3
  ECMWF_CUBE_START   first run date, YYYY-MM-DD (default: 7 days before ECMWF_CUBE_END)
  ECMWF_CUBE_END     last run date, YYYY-MM-DD (default: today, UTC)

Usage: python build.py                         # the last week, to the local default store
       python build.py --start 2026-12-01      # from 1 December 2026
       python build.py --update --skip-unchanged
                                               # add new runs (and drop runs before --start) as a
                                               # new commit; stop early if nothing changed
       ECMWF_CUBE_STORE=s3://my-bucket/ifs-0p1-oper python build.py --update
"""
import argparse
import os
import shutil
import time

import icechunk
import numpy as np
import pandas as pd
import xarray as xr
import zarr
from virtualizarr.manifests import ChunkManifest, ManifestArray
from virtualizarr.manifests.utils import create_v3_array_metadata

import common
import sources
from common import (LEAD_HOURS, LEAD_INDEX, chunk_arrays, codecs, complete_runs, param_meta, read_indexes,
                    repo_config, virtual_credentials)
from ecmwf_cube import DEFAULT_STORE

NLAT, NLON = 1801, 3600
LAT = np.round(np.linspace(90, -90, NLAT), 1)
# the GRIB grid starts at 180 E: label it -180..179.9 so longitude is monotonic (no reordering)
LON = np.round(np.arange(NLON) * 0.1 - 180, 1)
PL_LEVELS = [10, 50, 100, 150, 200, 250, 300, 400, 500, 600, 700, 850, 925, 1000]
SOIL_LAYERS = [1, 2, 3, 4]
SOIL_DEPTHS_CM = [(0, 7), (7, 28), (28, 100), (100, 289)]  # IFS land-surface layers

# ECMWF publishes these max/min fields under window-specific names; merge each into one variable
MERGED = {"10fg": "10fg", "10fg3": "10fg", "mx2t3": "mx2t", "mx2t6": "mx2t",
          "mn2t3": "mn2t", "mn2t6": "mn2t"}
WINDOW_COORD = {"10fg": "window_10fg", "mx2t": "window_2t", "mn2t": "window_2t"}
ACCUMULATED = {"tp", "cp", "sf", "ro", "ssr", "ssrd", "str", "strd", "ttr", "ewss", "nsss"}
STATIC = {"z", "sdor", "slor", "lsm"}
HEIGHT_M = {"2t": 2, "2d": 2, "mx2t": 2, "mn2t": 2, "10u": 10, "10v": 10, "10fg": 10,
            "100u": 100, "100v": 100}
# WMO GRIB2 code table 4.201 (precipitation type); ECMWF uses 0 for no precipitation
PTYPE = {0: "no_precipitation", 1: "rain", 2: "thunderstorm", 3: "freezing_rain",
         4: "mixed_ice", 5: "snow", 6: "wet_snow", 7: "mixture_of_rain_and_snow",
         8: "ice_pellets", 9: "graupel", 10: "hail", 11: "drizzle", 12: "freezing_drizzle"}


def window_hours(name):
    """Statistical window (h) of a merged max/min variable at each lead time; NaN at step 0."""
    out = []
    for h in LEAD_HOURS:
        if h == 0:
            out.append(np.nan)
        elif name == "10fg":
            out.append(1 if h <= 90 else 3 if h <= 144 else 6)
        else:
            out.append(3 if h <= 144 else 6)
    return np.array(out)


def virtual_var(dims, shape, arrays, name, attrs, dtype):
    md = create_v3_array_metadata(
        shape=shape, data_type=np.dtype(dtype), chunk_shape=tuple(1 for _ in shape[:-2]) + (NLAT, NLON),
        fill_value=np.nan, codecs=codecs(name), dimension_names=dims)
    return xr.Variable(dims, ManifestArray(metadata=md, chunkmanifest=ChunkManifest.from_arrays(**arrays)), attrs)


def common_coords(runs):
    init = np.array(runs, dtype="datetime64[ns]")
    lead = np.array(LEAD_HOURS, dtype="timedelta64[h]").astype("timedelta64[ns]")
    return init, lead, dict(
        init_time=("init_time", init, {"standard_name": "forecast_reference_time", "long_name": "forecast start (run) time"}),
        lead_time=("lead_time", lead, {"standard_name": "forecast_period", "long_name": "time since init_time"}),
        valid_time=(("init_time", "lead_time"), init[:, None] + lead[None, :], {"standard_name": "time", "long_name": "valid time"}),
        latitude=("latitude", LAT, {"standard_name": "latitude", "units": "degrees_north"}),
        longitude=("longitude", LON, {"standard_name": "longitude", "units": "degrees_east"}),
        spatial_ref=((), 0, {"grid_mapping_name": "latitude_longitude", "earth_radius": 6367470.0}),
    )


def build_pl(runs, listings, dtype):
    jobs = [(ri, step, key) for ri, run in enumerate(runs) for step, key in listings["pl"][run].items()]
    t0 = time.time()
    indexes = read_indexes([k for _, _, k in jobs])
    print(f"pl: read {len(jobs)} index files in {time.time() - t0:.1f}s")
    li = {lev: i for i, lev in enumerate(PL_LEVELS)}
    grid = (len(runs), len(LEAD_HOURS), len(PL_LEVELS), 1, 1)
    arrays, other = {}, set()
    for (ri, step, key), entries in zip(jobs, indexes):
        url = common.PREFIX + key.removesuffix(".index") + ".grib2"
        for e in entries:
            p, lev = e["param"], int(e.get("levelist", -1))
            if lev not in li or int(e["step"]) != step:
                other.add((p, lev))
                continue
            a = arrays.setdefault(p, chunk_arrays(grid))
            ix = (ri, LEAD_INDEX[step], li[lev], 0, 0)
            a["paths"][ix], a["offsets"][ix], a["lengths"][ix] = url, e["_offset"], e["_length"]
    if other:
        print("pl: index entries ignored:", sorted(other))
    init, lead, coords = common_coords(runs)
    coords["level"] = ("level", np.array(PL_LEVELS, float), {"units": "hPa", "long_name": "pressure level", "positive": "down"})
    dims = ("init_time", "lead_time", "level", "latitude", "longitude")
    shape = (len(runs), len(LEAD_HOURS), len(PL_LEVELS), NLAT, NLON)
    data = {p: virtual_var(dims, shape, a, p, {**param_meta(p, "isobaricInhPa"), "grid_mapping": "spatial_ref"}, dtype)
            for p, a in sorted(arrays.items())}
    return xr.Dataset(data, coords=coords, attrs={
        "title": "ECMWF IFS 0.1° deterministic forecast (oper): pressure levels"})


def build_sfc(runs, listings, dtype):
    jobs = [(ri, step, key) for ri, run in enumerate(runs) for step, key in listings["sfc"][run].items()]
    t0 = time.time()
    indexes = read_indexes([k for _, _, k in jobs])
    print(f"sfc: read {len(jobs)} index files in {time.time() - t0:.1f}s")
    nr, nl = len(runs), len(LEAD_HOURS)
    arrays, static, sources = {}, {}, {}
    for (ri, step, key), entries in zip(jobs, indexes):
        url = common.PREFIX + key.removesuffix(".index") + ".grib2"
        for e in entries:
            p = e["param"]
            if int(e["step"]) != step:
                continue
            if p in STATIC:
                # take each static field from the first run that has it at step 0
                if step == 0 and p not in static:
                    static[p] = (url, e["_offset"], e["_length"])
                    sources[p] = f"{pd.Timestamp(runs[ri]):%Y-%m-%d %Hz} step 0"
                continue
            name = MERGED.get(p, p)
            if name in WINDOW_COORD and step == 0:
                continue  # step-0 max/min and gust messages are placeholders
            if p in ("sot", "vsw"):
                grid, ix = (nr, nl, len(SOIL_LAYERS), 1, 1), (ri, LEAD_INDEX[step], int(e["levelist"]) - 1, 0, 0)
            else:
                grid, ix = (nr, nl, 1, 1), (ri, LEAD_INDEX[step], 0, 0)
            a = arrays.setdefault(name, chunk_arrays(grid))
            if a["lengths"][ix]:
                raise ValueError(f"two messages for {name} at {ix}")
            a["paths"][ix], a["offsets"][ix], a["lengths"][ix] = url, e["_offset"], e["_length"]

    init, lead, coords = common_coords(runs)
    coords["soil_layer"] = ("soil_layer", np.array(SOIL_LAYERS), {"long_name": "IFS soil layer (1 = top)"})
    coords["soil_depth_top"] = ("soil_layer", np.array([d[0] for d in SOIL_DEPTHS_CM], float), {"units": "cm", "positive": "down"})
    coords["soil_depth_bottom"] = ("soil_layer", np.array([d[1] for d in SOIL_DEPTHS_CM], float), {"units": "cm", "positive": "down"})
    for name in ("10fg", "mx2t"):
        cname = WINDOW_COORD[name]
        coords[cname] = ("lead_time", window_hours(name),
                         {"units": "hours", "long_name": f"length of the statistical window ending at valid_time ({'10fg' if name == '10fg' else 'mx2t, mn2t'})"})

    data = {}
    for name, a in sorted(arrays.items()):
        attrs = {**param_meta(name), "grid_mapping": "spatial_ref"}
        if name in HEIGHT_M:
            attrs["height_above_ground"] = f"{HEIGHT_M[name]} m"
        if name in ACCUMULATED:
            attrs["cell_methods"] = "lead_time: sum (accumulated from init_time)"
            attrs["comment"] = "Accumulated from init_time to valid_time; difference lead times for interval amounts."
        if name in WINDOW_COORD:
            stat = "maximum" if name != "mn2t" else "minimum"
            attrs["cell_methods"] = f"lead_time: {stat} (window: {WINDOW_COORD[name]})"
            attrs["coordinates"] = WINDOW_COORD[name]
            attrs["comment"] = ("Merged from ECMWF's window-specific fields "
                                f"({', '.join(k for k, v in MERGED.items() if v == name)}); "
                                f"the window length at each lead time is in {WINDOW_COORD[name]}. "
                                "Missing at lead_time 0.")
        if name == "ptype":
            attrs["flag_values"] = list(PTYPE)
            attrs["flag_meanings"] = " ".join(PTYPE.values())
        if name in ("sot", "vsw"):
            dims = ("init_time", "lead_time", "soil_layer", "latitude", "longitude")
            shape = (nr, nl, len(SOIL_LAYERS), NLAT, NLON)
        else:
            dims = ("init_time", "lead_time", "latitude", "longitude")
            shape = (nr, nl, NLAT, NLON)
        data[name] = virtual_var(dims, shape, a, name, attrs, dtype)
    for name, (url, off, length) in sorted(static.items()):
        arr = chunk_arrays((1, 1))
        arr["paths"][0, 0], arr["offsets"][0, 0], arr["lengths"][0, 0] = url, off, length
        attrs = {**param_meta(name), "grid_mapping": "spatial_ref", "source_run": sources[name],
                 "comment": "Invariant field, taken from one run."}
        if name == "z":
            attrs["long_name"] = "Surface geopotential (orography)"
        data[name] = virtual_var(("latitude", "longitude"), (NLAT, NLON), arr, name, attrs, dtype)
    return xr.Dataset(data, coords=coords, attrs={
        "title": "ECMWF IFS 0.1° deterministic forecast (oper): surface and single-level fields"})


ROOT_ATTRS = {
    "title": "ECMWF IFS 0.1° deterministic forecast (oper): virtual cube",
    "source": None,  # set in main() for the source in use
    "license": "CC-BY-4.0, subject to the ECMWF Terms of Use",
    "decoding": "Each chunk is one GRIB2 message: install gribberish to read the data.",
    "groups": "pl: pressure levels; sfc: surface and single-level fields",
}


SOURCE_ATTR = {
    "s3": "ECMWF open data on AWS Open Data, s3://ecmwf-forecasts; GRIB2 messages referenced in place",
    "azure": ("ECMWF open data on Microsoft Planetary Computer, az://ecmwf "
              "(account ai4edataeuwest); GRIB2 messages referenced in place"),
}


def main():
    today = pd.Timestamp.now("UTC").strftime("%Y-%m-%d")
    end = os.environ.get("ECMWF_CUBE_END") or today
    start = os.environ.get("ECMWF_CUBE_START") or (pd.Timestamp(end) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("--start", default=start, help=f"first run date (default {start}: $ECMWF_CUBE_START, "
                                                   "else 7 days before --end)")
    ap.add_argument("--end", default=end, help=f"last run date (default {end}: $ECMWF_CUBE_END, else today)")
    ap.add_argument("--source", choices=sorted(sources.PREFIXES), default=common.SOURCE,
                    help=f"where the GRIB2 files are read from (default {common.SOURCE}: $ECMWF_CUBE_SOURCE, "
                         "else azure)")
    ap.add_argument("--store", default=DEFAULT_STORE,
                    help=f"where to write the cube: a local path or s3://bucket/prefix (default {DEFAULT_STORE}: "
                         "$ECMWF_CUBE_STORE, else data/ifs-0p1-oper.icechunk here)")
    ap.add_argument("--dtype", default="float32")
    ap.add_argument("--update", action="store_true",
                    help="if the cube exists, rebuild it as a new commit on main (readers see the change at "
                         "once; older snapshots stay) instead of replacing (local) or refusing (s3)")
    ap.add_argument("--skip-unchanged", action="store_true",
                    help="with --update: stop without writing if the cube already holds exactly these runs")
    a = ap.parse_args()
    kind = sources.store_kind(a.store)
    if kind == "http":
        raise SystemExit(f"{a.store} is read-only: write to a local path or s3://bucket/prefix")
    common.use_source(a.source)
    ROOT_ATTRS["source"] = SOURCE_ATTR[a.source]

    t_all = time.time()
    runs, listings, skipped = complete_runs(a.start, a.end)
    if not runs:
        raise SystemExit(f"no complete runs between {a.start} and {a.end} on {a.source}")
    print(f"{len(runs)} complete runs {runs[0]:%Y-%m-%d %Hz} .. {runs[-1]:%Y-%m-%d %Hz}; "
          f"incomplete (skipped): {[f'{r:%m-%d %Hz}' for r in skipped]}")

    storage, existing = sources.cube_storage(a.store), None
    if a.update and icechunk.Repository.exists(storage):
        existing = icechunk.Repository.open(storage, config=repo_config(),
                                            authorize_virtual_chunk_access=virtual_credentials())
        attrs = dict(zarr.open_group(existing.readonly_session("main").store, mode="r", zarr_format=3).attrs)
        if attrs.get("source") and attrs["source"] != ROOT_ATTRS["source"]:
            raise SystemExit(f"{a.store} references a different source ({attrs['source']}): "
                             f"a cube holds one source; use another --store, or --source to match")
        old = xr.open_zarr(existing.readonly_session("main").store, group="sfc",
                           consolidated=False, zarr_format=3)
        have = [pd.Timestamp(t) for t in old.init_time.values]
        new_runs = [r for r in runs if r not in have]
        gone = [r for r in have if r not in runs]
        print(f"{a.store} holds {len(have)} runs {have[0]:%Y-%m-%d %Hz} .. {have[-1]:%Y-%m-%d %Hz}; "
              f"new: {[f'{r:%m-%d %Hz}' for r in new_runs]}; dropped (before --start, or no longer "
              f"complete): {[f'{r:%m-%d %Hz}' for r in gone]}")
        if a.skip_unchanged and not new_runs and not gone:
            print("unchanged: nothing to write")
            return
    pl = build_pl(runs, listings, a.dtype)
    sfc = build_sfc(runs, listings, a.dtype)
    for name, ds in (("pl", pl), ("sfc", sfc)):
        print(f"\n[{name}]", dict(ds.sizes), f"{len(ds.data_vars)} variables: {' '.join(ds.data_vars)}")

    if existing is not None:
        repo = existing
    elif kind == "local":
        path = os.path.abspath(os.path.expanduser(a.store))
        if os.path.exists(path) and not os.path.exists(os.path.join(path, "repo")):
            raise SystemExit(f"{path} exists but isn't an Icechunk repository: not replacing it")
        shutil.rmtree(path, ignore_errors=True)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        repo = icechunk.Repository.create(sources.cube_storage(path), config=repo_config(),
                                          authorize_virtual_chunk_access=virtual_credentials())
    else:
        if icechunk.Repository.exists(storage):
            raise SystemExit(f"{a.store} already holds a cube: pass --update, remove it, or use another prefix")
        repo = icechunk.Repository.create(storage, config=repo_config(),
                                          authorize_virtual_chunk_access=virtual_credentials())
    s = repo.writable_session("main")
    root = zarr.open_group(s.store, mode="a")
    root.attrs.update(ROOT_ATTRS)
    for g in ("pl", "sfc"):  # an update replaces both groups in this one commit
        if g in root:
            del root[g]
    pl.vz.to_icechunk(s.store, group="pl")
    sfc.vz.to_icechunk(s.store, group="sfc")
    verb = "update" if existing is not None else "build"
    commit = s.commit(f"{verb} pl + sfc: {len(runs)} runs, {runs[0]:%Y-%m-%d %Hz} .. {runs[-1]:%Y-%m-%d %Hz}")
    print(f"\nwrote {a.store}: commit {commit}; total {time.time() - t_all:.1f}s")


if __name__ == "__main__":
    main()
