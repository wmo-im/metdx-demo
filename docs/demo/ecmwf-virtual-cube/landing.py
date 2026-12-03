#!/usr/bin/env python3
"""Publish (or check) a landing page at a published cube's own web address.

Only for a cube in an S3-compatible bucket that is also readable on the web (for example a
Cloudflare R2 bucket with public access, or an S3 bucket behind a website or CDN address).
The cube's public address, e.g. https://example.org/ifs-0p1-oper, is an Icechunk repository's
base path: its files sit under it (…/repo, …/snapshots/…), and Icechunk clients add those paths
themselves. Without a page, a person or link checker opening the address itself gets a 404. This
stores a small HTML page at exactly that key (no trailing slash), beside the repository's files
and outside every folder Icechunk reads or garbage-collects.

The page is generated from the cube itself (runs, newest run, latest snapshot), so rebuild it after
every update (update.sh does).

Configuration: environment variables (command-line options override them)
  ECMWF_CUBE_STORE       the cube, as s3://bucket/prefix (credentials from the AWS_* variables)
  ECMWF_CUBE_PUBLIC_URL  the same cube's public https:// address

Examples:
    python landing.py                    # build from the cube, upload, then check the public page
    python landing.py --check            # only check: the public page exists and matches the cube
    python landing.py --dry-run --out page.html   # build and write locally, upload nothing
"""
import argparse
import html
import os
import sys
import urllib.request

import pandas as pd
import xarray as xr

import sources
from ecmwf_cube import DEFAULT_STORE, open_repo

MARKER = "<!-- ecmwf-virtual-cube landing page -->"
SOURCE_CODE = "https://github.com/wmo-im/metdx-demo/tree/main/docs/demo/ecmwf-virtual-cube"


def cube_state(repo_url):
    repo = open_repo(repo_url)
    snap = next(iter(repo.ancestry(branch="main")))
    store = repo.readonly_session("main").store
    sfc = xr.open_zarr(store, group="sfc", consolidated=False, zarr_format=3)
    pl = xr.open_zarr(store, group="pl", consolidated=False, zarr_format=3)
    runs = pd.to_datetime(sfc.init_time.values)
    return {"snapshot": snap.id, "written": snap.written_at, "message": snap.message,
            "n_runs": len(runs), "first": runs[0], "newest": runs[-1],
            "sfc": sorted(sfc.data_vars), "pl": sorted(pl.data_vars),
            "levels": [int(v) for v in pl.level.values]}


def render(st, public_url):
    e = html.escape
    code = f'''import icechunk, xarray as xr
import gribberish  # registers the GRIB2 codec the chunks need

prefix = "az://ecmwf/"   # where the chunks' GRIB2 bytes are: Microsoft Planetary Computer
config = icechunk.RepositoryConfig.default()
config.set_virtual_chunk_container(icechunk.VirtualChunkContainer(
    prefix, icechunk.ObjectStoreConfig.Azure({{"account": "ai4edataeuwest"}})))

def sas():  # free read-only token, about an hour; Icechunk renews it
    import datetime, json, urllib.request
    d = json.load(urllib.request.urlopen(
        "https://planetarycomputer.microsoft.com/api/sas/v1/token/ai4edataeuwest/ecmwf"))
    exp = datetime.datetime.fromisoformat(d["msft:expiry"].replace("Z", "+00:00"))
    return icechunk.AzureRefreshableCredential.SasToken(
        d["token"], expires_after=exp - datetime.timedelta(minutes=5))

repo = icechunk.Repository.open(
    icechunk.http_storage("{public_url}"), config=config,
    authorize_virtual_chunk_access=icechunk.containers_credentials(
        {{prefix: icechunk.azure_refreshable_credentials(sas)}}))
sfc = xr.open_zarr(repo.readonly_session("main").store, group="sfc",
                   consolidated=False, zarr_format=3)
sfc["2t"].sel(init_time=sfc.init_time[-1]).isel(lead_time=0).plot()'''
    return f"""<!doctype html>
{MARKER}
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ECMWF IFS 0.1° deterministic forecast: Icechunk cube</title>
<style>
 body{{font:15px/1.55 system-ui,sans-serif;max-width:860px;margin:32px auto;padding:0 20px;color:#111;background:#fcfcfb}}
 h1{{font-size:1.5em;margin-bottom:.2em}} code,pre{{font:13px/1.45 ui-monospace,Menlo,monospace}}
 pre{{background:#f1f0ec;padding:14px;border-radius:6px;overflow:auto}} table{{border-collapse:collapse}}
 td{{padding:3px 14px 3px 0;vertical-align:top}} td:first-child{{color:#555}} a{{color:#1d62b5}}
 @media (prefers-color-scheme:dark){{body{{background:#151514;color:#eee}} pre{{background:#232321}} td:first-child{{color:#aaa}} a{{color:#7fb2f0}}}}
</style></head><body>
<h1>ECMWF IFS 0.1° deterministic forecast: Icechunk cube</h1>
<p>This address is an <a href="https://icechunk.io/">Icechunk</a> repository (Zarr v3): an analysis-ready view of ECMWF's open-data
IFS 0.1° forecasts (stream <code>oper</code>), read-only. It holds only references. Each chunk is one GRIB2 message, read by byte
range from ECMWF's open data on Microsoft Planetary Computer and decoded with <a href="https://github.com/mpiannucci/gribberish">gribberish</a>.
Open it with <code>icechunk.http_storage</code> using this address as the base; the files under it aren't meant to be read directly.</p>

<h2>Contents</h2>
<table>
<tr><td>Runs</td><td>{st['n_runs']}: {st['first']:%Y-%m-%d %Hz} to {st['newest']:%Y-%m-%d %Hz} (00, 06, 12 and 18z; 00/12z to 360 h, 06/18z to 144 h)</td></tr>
<tr><td>Groups</td><td><code>sfc</code>: {len(st['sfc'])} surface and single-level fields; <code>pl</code>: {len(st['pl'])} fields on {len(st['levels'])} pressure levels ({st['levels'][0]}–{st['levels'][-1]} hPa)</td></tr>
<tr><td>Dimensions</td><td><code>init_time</code> × <code>lead_time</code> [× <code>level</code>] × <code>latitude</code> × <code>longitude</code>, 0.1° global (1801 × 3600)</td></tr>
<tr><td>Latest update</td><td>{st['written']:%Y-%m-%d %H:%MZ}, snapshot <code>{e(st['snapshot'])}</code>: {e(st['message'])}</td></tr>
</table>

<h2>Open it (Python)</h2>
<p>Needs <code>icechunk</code>, <code>xarray</code>, <code>zarr</code> and <code>gribberish</code>.</p>
<pre>{e(code)}</pre>

<h2>More</h2>
<ul>
<li><a href="{e(SOURCE_CODE)}">The code that builds it</a> (wmo-im/metdx-demo)</li>
<li><a href="https://www.ecmwf.int/en/forecasts/datasets/open-data">ECMWF open data</a>: CC-BY-4.0, subject to the
<a href="https://apps.ecmwf.int/datasets/licences/general/">ECMWF Terms of Use</a>. Data © ECMWF.</li>
<li><a href="https://icechunk.io/en/latest/spec/">Icechunk format specification</a></li>
</ul>
<p><small>An independent demo; not produced, endorsed or supported by ECMWF. This page is regenerated whenever the cube is updated.</small></p>
</body></html>
"""


def check(public_url, st):
    """The public page exists, is HTML, and describes the cube's current snapshot."""
    # a cache-busting query, so a copy Cloudflare cached before the update isn't what we check
    req = urllib.request.Request(f"{public_url}?v={st['snapshot']}", headers={"Cache-Control": "no-cache",
                                                              # Cloudflare refuses Python's default user agent
                                                              "User-Agent": "ecmwf-virtual-cube-landing-check/1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        ctype, body = r.headers.get("Content-Type", ""), r.read().decode()
    problems = []
    if not ctype.startswith("text/html"):
        problems.append(f"Content-Type is {ctype!r}, not text/html")
    if MARKER not in body:
        problems.append("not the landing page")
    if st["snapshot"] not in body:
        problems.append(f"out of date: doesn't mention the current snapshot {st['snapshot']}")
    if f"{st['newest']:%Y-%m-%d %Hz}" not in body:
        problems.append(f"out of date: doesn't mention the newest run {st['newest']:%Y-%m-%d %Hz}")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("--repo", default=DEFAULT_STORE,
                    help=f"the cube, s3://bucket/prefix (default {DEFAULT_STORE}: $ECMWF_CUBE_STORE)")
    ap.add_argument("--public-url", default=os.environ.get("ECMWF_CUBE_PUBLIC_URL"),
                    help="its public https:// address (default: $ECMWF_CUBE_PUBLIC_URL)")
    ap.add_argument("--check", action="store_true", help="only check the public page (read-only, no keys)")
    ap.add_argument("--dry-run", action="store_true", help="build the page but don't upload it")
    ap.add_argument("--out", help="also write the page to this file")
    a = ap.parse_args()
    if not a.public_url:
        sys.exit("no public address: set ECMWF_CUBE_PUBLIC_URL or pass --public-url")
    a.public_url = a.public_url.rstrip("/")
    if not a.check and not a.dry_run and sources.store_kind(a.repo) != "s3":
        sys.exit(f"{a.repo}: the landing page is uploaded to the cube's bucket, so --repo must be "
                 "s3://bucket/prefix (or use --dry-run)")

    # with --check, read the cube through the public address: no keys needed
    st = cube_state(a.public_url if a.check else a.repo)
    print(f"cube: {st['n_runs']} runs, {st['first']:%Y-%m-%d %Hz} .. {st['newest']:%Y-%m-%d %Hz}; "
          f"snapshot {st['snapshot']} ({st['written']:%Y-%m-%d %H:%MZ})")
    if not a.check:
        page = render(st, a.public_url)
        if a.out:
            open(a.out, "w").write(page)
            print(f"wrote {a.out}")
        if a.dry_run:
            return
        import obstore
        bucket, prefix = sources.parse_s3_url(a.repo)
        # the key is the repository prefix itself, with no trailing slash: beside its files, not among them
        obstore.put(sources.s3_object_store(bucket), prefix, page.encode(),
                    attributes={"Content-Type": "text/html; charset=utf-8", "Cache-Control": "max-age=60"})
        print(f"uploaded {len(page.encode()):,} bytes to s3://{bucket}/{prefix}")
    problems = check(a.public_url, st)
    if problems:
        print("landing page FAILED: " + "; ".join(problems))
        sys.exit(1)
    print(f"landing page OK: {a.public_url}")


if __name__ == "__main__":
    main()
