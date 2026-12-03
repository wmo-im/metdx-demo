"""Plot one sfc or pl field from the virtual cube on a regional map with earthkit-plots.

Example (2 m temperature, 9 am GMT on 6 November, UK and Ireland):
    SSL_CERT_FILE=/etc/ssl/cert.pem python plot_map.py 2t 2026-11-06T09:00 plots/2t_uk.png

The newest run that covers the valid time is used unless --init is given. cartopy downloads
coastlines on first use (hence SSL_CERT_FILE on python.org builds of Python).
"""
import argparse
import os
import time

import earthkit.plots as ekp
import numpy as np
import pandas as pd

from ecmwf_cube import open_cube

DOMAINS = {"uk-ireland": [-11.0, 3.0, 49.0, 61.0]}  # lon_min, lon_max, lat_min, lat_max
MARGIN = 3.0  # degrees of data beyond the map edges, so the projected map has no empty corners


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("param", help="ECMWF short name, e.g. 2t, msl, t")
    p.add_argument("valid", help="valid time (UTC), e.g. 2026-11-06T09:00")
    p.add_argument("output", help="output image, e.g. plots/2t_uk.png")
    p.add_argument("--group", default="sfc", choices=["sfc", "pl"])
    p.add_argument("--level", type=float, help="pressure level (hPa) for pl")
    p.add_argument("--init", help="run (init_time, UTC); default: newest run covering valid")
    p.add_argument("--domain", default="uk-ireland", choices=sorted(DOMAINS))
    p.add_argument("--units", default=None, help="display units (default: celsius for temperatures)")
    p.add_argument("--repo", default=None, help="the cube: a local path, s3://bucket/prefix or a read-only "
                                                 "https:// URL (default: $ECMWF_CUBE_STORE, else the local build)")
    p.add_argument("--style", default="fitted", choices=["fitted", "earthkit"],
                   help="fitted: colour scale fitted to the data (default); earthkit: the built-in style")
    p.add_argument("--cache", help="NetCDF file to reuse the cropped field from (written on first read)")
    a = p.parse_args()

    if a.cache and os.path.exists(a.cache):
        import xarray as xr
        da = xr.open_dataarray(a.cache)
        init, valid = da["init_time"].values, da["valid_time"].values
        lead = da["lead_time"].values
        hours = int(lead / np.timedelta64(1, "h"))
        print(f"using cached {a.cache}")
        return plot(a, da, init, valid, lead, hours)
    ds = open_cube(a.group, repo=a.repo)
    valid = np.datetime64(pd.Timestamp(a.valid), "ns")
    if a.init:
        init = np.datetime64(pd.Timestamp(a.init), "ns")
    else:
        covering = [t for t in ds.init_time.values if t <= valid and valid - t <= ds.lead_time.values.max()]
        init = max(covering)
    lead = valid - init
    lon0, lon1, lat0, lat1 = DOMAINS[a.domain]
    da = ds[a.param].sel(init_time=init, lead_time=lead)
    if a.level is not None:
        da = da.sel(level=a.level)
    da = da.sel(latitude=slice(lat1 + MARGIN, lat0 - MARGIN), longitude=slice(lon0 - MARGIN, lon1 + MARGIN))
    t0 = time.time()
    da = da.load()  # decodes one whole GRIB message (the full global field), then crops
    if np.isnan(da.values).all():
        raise SystemExit(f"no data for {a.param} at {pd.Timestamp(init):%Y-%m-%d %Hz} + {lead}")
    hours = int(lead / np.timedelta64(1, "h"))
    print(f"read {a.param} for run {pd.Timestamp(init):%Y-%m-%d %Hz} +{hours} h in {time.time() - t0:.1f}s")
    if a.cache:
        da.drop_vars(["spatial_ref", "window_10fg", "window_2t"], errors="ignore").to_netcdf(a.cache)
    plot(a, da, init, valid, lead, hours)


def plot(a, da, init, valid, lead, hours):
    units = a.units or ("celsius" if da.attrs.get("units") == "K" else None)
    chart = ekp.Map(domain=DOMAINS[a.domain])
    kw = {"units": units} if units else {}
    if a.style == "fitted":
        # zorder=1 keeps the field beneath coastlines and gridlines (as in grib-utils' grib_plot.py)
        chart.quickplot(da, style=None, zorder=1, **kw)
    else:
        chart.quickplot(da, **kw)
    chart.coastlines()
    chart.borders()
    chart.gridlines()
    chart.legend()
    chart.title(f"{da.attrs.get('long_name', a.param)}: {pd.Timestamp(valid):%Y-%m-%d %H:%M} UTC\n"
                f"ECMWF IFS 0.1°, run {pd.Timestamp(init):%Y-%m-%d %H}z +{hours} h")
    chart.save(a.output, dpi=150)
    print(f"saved {a.output}")


if __name__ == "__main__":
    main()
