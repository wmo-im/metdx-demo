#!/usr/bin/env python3
"""Show the chunk references behind one variable of the cube: which GRIB2 file and byte range
each chunk reads.

Icechunk's Python API summarises manifests but doesn't list each reference's offset and length,
so this rebuilds them from the .index files, the way build.py made them. With --verify it also
reads the first 16 bytes of every chunk through the cube itself and checks they are a GRIB2
header whose total length matches the reference: proof the manifest holds these references.

Examples:
    python show_refs.py sfc 2t                                  # latest run, every lead time
    python show_refs.py sfc 2t --init 2026-11-05T12 --lead 0 24 48 --verify
    python show_refs.py pl t --level 850 --lead 24 --verify
    python show_refs.py sfc sot --soil-layer 1 --lead 6
    python show_refs.py sfc lsm                                 # an invariant (static) field
    python show_refs.py sfc 2t --csv refs.csv                   # also write a CSV
    python show_refs.py sfc 2t --repo s3://my-bucket/ifs-0p1-oper     # another cube

The cube defaults to $ECMWF_CUBE_STORE, else the local build (ecmwf_cube.DEFAULT_STORE). The .index
files are read from the source the cube references (S3 or Azure), found from its "source" attribute.
"""
import argparse
import asyncio
import csv
import sys

import numpy as np
import pandas as pd
import xarray as xr
import zarr
from zarr.abc.store import RangeByteRequest
from zarr.core.buffer import default_buffer_prototype

import common
from build import MERGED, STATIC
from ecmwf_cube import DEFAULT_STORE, open_repo


def cube_source(root_attrs):
    return "azure" if "Planetary Computer" in str(root_attrs.get("source", "")) else "s3"


def index_names(var):
    """ECMWF param names that build.py stored under this variable (mx2t <- mx2t3, mx2t6, ...)."""
    return {p for p, v in MERGED.items() if v == var} or {var}


def find_entry(entries, names, step, levelist=None):
    for e in entries:
        if e["param"] in names and int(e["step"]) == step and (
                levelist is None or int(e.get("levelist", -1)) == levelist):
            return e
    return None


async def grib_header(store, key, limit, tries=6):
    """(starts with b'GRIB', edition, total length) from a chunk's first 16 bytes.
    limit: a semaphore; public bucket addresses (e.g. r2.dev) answer bursts with 429 Too Many Requests."""
    for attempt in range(tries):
        try:
            async with limit:
                buf = await store.get(key, default_buffer_prototype(), byte_range=RangeByteRequest(0, 16))
            break
        except Exception as exc:
            if "429" not in str(exc) or attempt == tries - 1:
                raise
            await asyncio.sleep(2 ** attempt)
    if buf is None:
        return None
    b = buf.to_bytes()
    return b[:4] == b"GRIB", b[7], int.from_bytes(b[8:16], "big")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("group", choices=["pl", "sfc"])
    ap.add_argument("var", help="variable name in the cube, e.g. 2t, msl, t, mx2t, sot")
    ap.add_argument("--init", help="run (init_time), e.g. 2026-11-05T12; default: the latest run")
    ap.add_argument("--lead", type=int, nargs="+", help="lead times in hours (default: all the run has)")
    ap.add_argument("--level", type=int, help="pressure level in hPa (pl; default 850)")
    ap.add_argument("--soil-layer", type=int, help="soil layer 1-4 (sot, vsw; default 1)")
    ap.add_argument("--repo", default=DEFAULT_STORE, help=f"cube to inspect (default {DEFAULT_STORE})")
    ap.add_argument("--verify", action="store_true", help="read each chunk's GRIB2 header through the cube")
    ap.add_argument("--csv", help="also write the table to this CSV file")
    a = ap.parse_args()

    repo = open_repo(a.repo)
    session = repo.readonly_session("main")
    root = zarr.open_group(session.store, mode="r", zarr_format=3)
    group = root[a.group]
    # coordinates are CF-encoded in zarr: let xarray decode them
    ds = xr.open_zarr(session.store, group=a.group, consolidated=False, zarr_format=3)
    if a.var not in ds.data_vars:
        sys.exit(f"{a.group} has no variable {a.var!r}; it has: {' '.join(sorted(ds.data_vars))}")
    arr = group[a.var]
    dims = arr.metadata.dimension_names
    source = cube_source(dict(root.attrs))
    common.use_source(source)
    names = index_names(a.var)

    init = ds["init_time"].values.astype("datetime64[ns]")
    lead_h = (ds["lead_time"].values.astype("timedelta64[ns]") // np.timedelta64(1, "h")).astype(int)

    if a.var in STATIC:
        # an invariant field: one chunk, taken from the run named in its source_run attribute
        run_s, _, step_s = str(arr.attrs.get("source_run", "")).partition(" step ")
        jobs = [((0, 0), pd.Timestamp(run_s.replace("z", ":00")), int(step_s or 0), None, None)]
    else:
        ri = len(init) - 1 if not a.init else int(np.searchsorted(init, np.datetime64(pd.Timestamp(a.init))))
        if ri >= len(init) or (a.init and init[ri] != np.datetime64(pd.Timestamp(a.init))):
            sys.exit(f"no run {a.init}; runs go from {str(init[0])[:13]} to {str(init[-1])[:13]}")
        run = pd.Timestamp(init[ri])
        long_run = run.hour in common.LONG_RUN_HOURS
        leads = a.lead or [h for h in lead_h if long_run or h <= 144]
        bad = [h for h in leads if h not in common.LEAD_INDEX]
        if bad:
            sys.exit(f"no lead times {bad} h: they are 0-144 every 3 h, then 150-360 every 6 h")
        extra, levelist = None, None
        if "level" in dims:
            level = a.level or 850
            levels = [int(v) for v in ds["level"].values]
            if level not in levels:
                sys.exit(f"no level {level} hPa; levels: {levels}")
            extra, levelist = ("level", levels.index(level), level), level
        elif "soil_layer" in dims:
            layer = a.soil_layer or 1
            extra, levelist = ("soil_layer", layer - 1, layer), layer
        jobs = []
        for h in leads:
            ix = (ri, common.LEAD_INDEX[h]) + ((extra[1],) if extra else ()) + (0, 0)
            jobs.append((ix, run, h, extra, levelist))

    # one .index per (run, step) file
    keys = sorted({common.file_key(run, step, a.group, "index") for _, run, step, _, _ in jobs})
    indexes = dict(zip(keys, common.read_indexes(keys)))

    rows = []
    for ix, run, step, extra, levelist in jobs:
        key = common.file_key(run, step, a.group, "index")
        e = find_entry(indexes[key], names, step, levelist)
        url = common.PREFIX + key.removesuffix(".index") + ".grib2"
        row = {"chunk": "/".join(map(str, ix)), "init_time": f"{run:%Y-%m-%d %Hz}", "lead_h": step}
        if extra:
            row[extra[0]] = extra[2]
        row.update(url=url, offset=e["_offset"] if e else "", length=e["_length"] if e else "",
                   param=e["param"] if e else "(no message)")
        rows.append(row)

    if a.verify:
        prefix = f"{a.group}/{a.var}/c/"
        async def check_all():
            limit = asyncio.Semaphore(4)
            first = [await grib_header(session.store, prefix + rows[0]["chunk"], limit)]  # loads the manifest once
            rest = await asyncio.gather(*(grib_header(session.store, prefix + r["chunk"], limit) for r in rows[1:]))
            return first + list(rest)
        for r, h in zip(rows, asyncio.run(check_all())):
            if h is None:
                r["verified"] = "no chunk" if r["length"] == "" else "MISSING"
            else:
                is_grib, edition, total = h
                ok = is_grib and edition == 2 and total == r["length"]
                r["verified"] = "ok" if ok else f"MISMATCH (GRIB={is_grib} ed={edition} len={total})"

    print(f"{a.group}/{a.var}  dims {dims}  shape {arr.shape}  chunks {arr.chunks}")
    print(f"cube {a.repo}\nsource {source}: chunk references are byte ranges in {common.PREFIX}…\n")
    cols = list(rows[0])
    width = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in cols}
    print("  ".join(c.ljust(width[c]) for c in cols))
    for r in rows:
        print("  ".join(str(r[c]).ljust(width[c]) for c in cols))
    if a.verify:
        good = sum(r["verified"] == "ok" for r in rows)
        print(f"\nverified {good}/{len(rows)} chunks: each one's first bytes are a GRIB2 header of the referenced length")
    if a.csv:
        with open(a.csv, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
        print(f"wrote {a.csv}")


if __name__ == "__main__":
    main()
