"""Validate the sfc group: for every variable, read one chunk through the cube and compare it with
ecCodes decoding the referenced message; report the message's real identity and window.

    python validate_sfc.py                 # $ECMWF_CUBE_STORE, else the local build
    python validate_sfc.py s3://my-bucket/ifs-0p1-oper
"""
import random
import sys

import eccodes
import numpy as np
import obstore
import xarray as xr
import zarr

import common
from common import LEAD_HOURS, file_key, read_index, with_retries
from ecmwf_cube import DEFAULT_STORE, open_repo
from show_refs import cube_source

repo = open_repo(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_STORE)
session = repo.readonly_session("main")
common.use_source(cube_source(dict(zarr.open_group(session.store, mode="r", zarr_format=3).attrs)))
ds = xr.open_zarr(session.store, group="sfc", consolidated=False, zarr_format=3)
random.seed(7)
runs = ds.init_time.values


def eccodes_field(run, step, param, level=None):
    import pandas as pd
    run = pd.Timestamp(run)
    key = file_key(run, step, "sfc", "index")
    names = {"10fg": ("10fg", "10fg3"), "mx2t": ("mx2t3", "mx2t6"), "mn2t": ("mn2t3", "mn2t6")}.get(param, (param,))
    e = next(x for x in read_index(key) if x["param"] in names and (level is None or x.get("levelist") == str(level)))
    raw = bytes(with_retries(obstore.get_range, common.STORE, key.removesuffix(".index") + ".grib2",
                             start=e["_offset"], length=e["_length"]))
    h = eccodes.codes_new_from_message(raw)
    info = {k: eccodes.codes_get(h, k) for k in ("shortName", "stepType", "stepRange")}
    vals = eccodes.codes_get_values(h).reshape(1801, 3600)
    eccodes.codes_release(h)
    return info, vals


def load(da):
    return with_retries(da.load)


bad = 0
for name in ds.data_vars:
    v = ds[name]
    sel, level, run, step = {}, None, None, 0
    if "init_time" in v.dims:
        ri = random.randrange(len(runs))
        run = runs[ri]
        max_step = 360 if int(str(run)[11:13]) in (0, 12) else 144
        choices = [i for i, h in enumerate(LEAD_HOURS) if h <= max_step and (h > 0 or "window" not in str(v.attrs.get("cell_methods", "")))]
        li = random.choice(choices)
        step = LEAD_HOURS[li]
        sel = {"init_time": ri, "lead_time": li}
        if "soil_layer" in v.dims:
            level = random.choice([1, 2, 3, 4])
            sel["soil_layer"] = level - 1
    else:
        import pandas as pd
        run = pd.Timestamp(v.attrs["source_run"].split(" step")[0].replace("z", ""), tz=None)
    cube = load(v.isel(sel)).values.astype(np.float64)
    info, ref = eccodes_field(run, step, name, level)
    diff = np.nanmax(np.abs(cube - ref.astype(np.float32).astype(np.float64)))  # cube is declared float32
    window = ""
    for c in ("window_10fg", "window_2t"):
        if c in v.attrs.get("coordinates", ""):
            window = f" window {float(v[c].isel(lead_time=sel['lead_time']))} h"
    ok = diff == 0 and info["shortName"] in {name, "10fg3", "mx2t3", "mx2t6", "mn2t3", "mn2t6"}
    bad += not ok
    print(f"{'ok ' if ok else 'BAD'} {name:>7} {str(run)[:13]} +{step:>3}h{'' if level is None else f' layer {level}'}: "
          f"ecCodes {info['shortName']}/{info['stepType']}/{info['stepRange']}{window}; max|diff| {diff:.3g}")

# lsm invariant? compare step 0 of the first run with +360 h of the last 00z run
l0 = eccodes_field(runs[0], 0, "lsm")[1]
last00 = [r for r in runs if str(r)[11:13] == "00"][-1]
l1 = eccodes_field(last00, 360, "lsm")[1]
print(f"lsm identical between {str(runs[0])[:13]} +0h and {str(last00)[:13]} +360h: {np.array_equal(l0, l1)}")
print(f"\n{bad} problems")
