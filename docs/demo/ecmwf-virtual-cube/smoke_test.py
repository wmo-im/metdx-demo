#!/usr/bin/env python3
"""End-to-end check of a cube: open it, read known and fresh values, and draw a UK map.

Steps, each timed and reported PASS or FAIL (the exit code is non-zero if any step fails):
  1. open   open both groups and report the runs the cube holds
  2. known  2 m temperature at London, 2026-11-05 12z +24 h, must be 10.54 °C (the value read
            from S3 and from Azure on 5-6 November 2026); skipped if the cube lacks that run
  3. fresh  London 2 m temperature, 0-48 h, from the newest run (plausible values, no gaps)
  4. map    plot_map.py: 2 m temperature over the UK and Ireland at the next 09:00 UTC
            the newest run covers

Examples:
    python smoke_test.py                                    # $ECMWF_CUBE_STORE, else the local build
    python smoke_test.py --repo s3://my-bucket/ifs-0p1-oper
    python smoke_test.py --repo https://example.org/ifs-0p1-oper   # a published cube, read-only
    python smoke_test.py --valid 2026-11-08T12:00 --out plots/2t_uk_noon.png
    python smoke_test.py --no-map                           # steps 1-3 only
"""
import argparse
import os
import subprocess
import sys
import time

import numpy as np
import pandas as pd

from ecmwf_cube import DEFAULT_STORE, open_cube

LONDON = dict(latitude=51.5074, longitude=-0.1278)
KNOWN = (np.datetime64("2026-11-05T12:00"), pd.Timedelta("24h"), 10.54)  # run, lead, °C
HERE = os.path.dirname(os.path.abspath(__file__))

results = []


def step(name, fn):
    t0 = time.time()
    try:
        detail = fn()
        status = "SKIP" if isinstance(detail, str) and detail.startswith("skipped") else "PASS"
    except Exception as exc:  # report and carry on, so one failure doesn't hide the rest
        status, detail = "FAIL", f"{type(exc).__name__}: {str(exc).splitlines()[0][:200]}"
    dt = time.time() - t0
    results.append((name, status))
    print(f"{status:4}  {name:6} {dt:6.1f}s  {detail}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("--repo", default=DEFAULT_STORE, help=f"cube to test (default {DEFAULT_STORE})")
    ap.add_argument("--valid", help="map valid time (UTC); default: the next 09:00 the newest run covers")
    ap.add_argument("--out", help="map file (default: plots/smoke_2t_uk_<valid>.png)")
    ap.add_argument("--no-map", action="store_true", help="skip step 4")
    a = ap.parse_args()
    print(f"cube {a.repo}\n")

    cube = {}

    def open_step():
        cube["sfc"] = open_cube("sfc", repo=a.repo)
        cube["pl"] = open_cube("pl", repo=a.repo)
        init = cube["sfc"].init_time.values
        return (f"{len(init)} runs, {pd.Timestamp(init[0]):%Y-%m-%d %Hz} .. {pd.Timestamp(init[-1]):%Y-%m-%d %Hz}; "
                f"{len(cube['sfc'].data_vars)} sfc + {len(cube['pl'].data_vars)} pl variables")

    def known_step():
        run, lead, expect = KNOWN
        if run not in cube["sfc"].init_time.values:
            return f"skipped: the cube has no {pd.Timestamp(run):%Y-%m-%d %Hz} run"
        v = float(cube["sfc"]["2t"].sel(init_time=run, lead_time=lead).sel(**LONDON, method="nearest").values) - 273.15
        if not np.isfinite(v) or abs(v - expect) > 0.05:
            raise AssertionError(f"London 2t = {v:.2f} °C, expected {expect:.2f} °C")
        return f"London 2t {pd.Timestamp(run):%Y-%m-%d %Hz} +{lead.components.hours + 24 * lead.days} h = {v:.2f} °C (expected {expect:.2f})"

    def fresh_step():
        run = cube["sfc"].init_time.values[-1]
        series = cube["sfc"]["2t"].sel(init_time=run).isel(lead_time=slice(0, 17)).sel(**LONDON, method="nearest")
        vals = series.values - 273.15
        if np.isnan(vals).any() or not (-30 < vals.min() and vals.max() < 45):
            raise AssertionError(f"implausible values: {np.round(vals, 1)}")
        return (f"London 2t, run {pd.Timestamp(run):%Y-%m-%d %Hz}, 0-48 h: "
                f"{vals.min():.1f} .. {vals.max():.1f} °C over {len(vals)} lead times")

    def map_step():
        if a.no_map:
            return "skipped: --no-map"
        ds = cube["sfc"]
        newest = pd.Timestamp(ds.init_time.values[-1])
        if a.valid:
            valid = pd.Timestamp(a.valid)
        else:  # the next 09:00 UTC from now, if the newest run reaches it
            now = pd.Timestamp.now("UTC").tz_localize(None)
            valid = now.normalize() + pd.Timedelta("9h")
            if valid <= now:
                valid += pd.Timedelta("1D")
            reach = newest + pd.Timedelta(hours=360 if newest.hour in (0, 12) else 144)
            if valid > reach:
                raise AssertionError(f"newest run {newest:%Y-%m-%d %Hz} doesn't reach {valid:%Y-%m-%d %H:%M}")
        out = a.out or os.path.join(HERE, "plots", f"smoke_2t_uk_{valid:%Y%m%dT%H%M}.png")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        env = dict(os.environ)
        if "SSL_CERT_FILE" not in env:  # cartopy may download coastlines on first use
            import certifi
            env["SSL_CERT_FILE"] = certifi.where()
        run = subprocess.run([sys.executable, os.path.join(HERE, "plot_map.py"), "2t",
                              f"{valid:%Y-%m-%dT%H:%M}", out, "--repo", a.repo],
                             capture_output=True, text=True, env=env, cwd=HERE, timeout=600)
        lines = [l for l in (run.stdout + run.stderr).splitlines() if l.startswith(("read ", "saved ", "no data"))]
        if run.returncode or not os.path.exists(out) or os.path.getsize(out) < 10_000:
            tail = (run.stderr.strip().splitlines() or ["no output"])[-1]
            raise RuntimeError(f"plot_map.py failed: {tail}")
        return "; ".join(lines) or f"saved {out}"

    step("open", open_step)
    if "sfc" in cube:
        step("known", known_step)
        step("fresh", fresh_step)
        step("map", map_step)

    failed = [n for n, s in results if s == "FAIL"]
    print(f"\n{'FAILED: ' + ', '.join(failed) if failed else 'all checks passed'}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
