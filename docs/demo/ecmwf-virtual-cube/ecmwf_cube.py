"""Open the ECMWF IFS 0.1° oper virtual cube with settings that cope with throttling.

    from ecmwf_cube import open_cube
    sfc = open_cube("sfc")      # the cube at $ECMWF_CUBE_STORE, else the local default (DEFAULT_STORE)
    pl = open_cube("pl", repo="s3://my-bucket/ifs-0p1-oper")          # a cube in an S3-compatible bucket
    pub = open_cube("sfc", repo="https://example.org/ifs-0p1-oper")   # a published cube, read-only

Build a cube first with build.py (see the README). Each chunk is one GRIB2 message read straight
from ECMWF's open data, on Microsoft's Planetary Computer (az://ecmwf, the default source) or on
AWS (s3://ecmwf-forecasts), and decoded by gribberish (it must be installed; it registers the
"gribberish" zarr codec). The S3 bucket answers bursts with SlowDown (503), at times to almost
every request, and sometimes drops connections; Icechunk's own retry settings don't cover virtual
chunks, so reads go through RetryingStore, which retries those errors with backoff.
"""
from __future__ import annotations

import asyncio
import os
import random
from collections.abc import Iterable

import xarray as xr
from zarr.storage import WrapperStore

HERE = os.path.dirname(os.path.abspath(__file__))
# Where the cube is, unless a script or call says otherwise: $ECMWF_CUBE_STORE, else a folder here.
# A local path, s3://bucket/prefix (credentials from the AWS_* environment variables: see
# sources.py) or a read-only https:// address.
DEFAULT_STORE = os.environ.get("ECMWF_CUBE_STORE") or os.path.join(HERE, "data", "ifs-0p1-oper.icechunk")

TRANSIENT = ("SlowDown", "reduce your request rate", "Connection reset", "dispatch failure",
             "timed out", "timeout", "503", "500 Internal", "connection closed")


def is_transient(exc: BaseException) -> bool:
    text = str(exc)
    return any(s in text for s in TRANSIENT)


class RetryingStore(WrapperStore):
    """Retry reads that fail with transient errors (S3 SlowDown, resets), with jittered backoff."""

    def __init__(self, store, tries: int = 8, base_delay: float = 1.0, max_delay: float = 60.0):
        super().__init__(store)
        self.tries, self.base_delay, self.max_delay = tries, base_delay, max_delay

    def _with_store(self, store):
        return type(self)(store, self.tries, self.base_delay, self.max_delay)

    async def _retry(self, fn, *args):
        for attempt in range(self.tries):
            try:
                return await fn(*args)
            except Exception as exc:
                if attempt == self.tries - 1 or not is_transient(exc):
                    raise
                delay = min(self.max_delay, self.base_delay * 2 ** attempt)
                await asyncio.sleep(delay * (0.5 + random.random()))

    async def get(self, key, prototype, byte_range=None):
        return await self._retry(self._store.get, key, prototype, byte_range)

    async def get_partial_values(self, prototype, key_ranges: Iterable):
        key_ranges = list(key_ranges)
        return await self._retry(self._store.get_partial_values, prototype, key_ranges)


def repo_config(max_concurrent_requests: int = 8):
    """Virtual chunk containers for both sources (s3 and azure), so a cube on either opens
    without saying which."""
    import icechunk
    import sources

    config = icechunk.RepositoryConfig.default()
    config.max_concurrent_requests = max_concurrent_requests  # bursts trigger SlowDown
    for source in sources.PREFIXES:
        config.set_virtual_chunk_container(sources.virtual_chunk_container(source))
    return config


def open_repo(repo: str | None = None, max_concurrent_requests: int = 8):
    """The Icechunk repository at `repo` (default DEFAULT_STORE): a local path, s3://bucket/prefix
    or a read-only https:// URL."""
    import icechunk
    import sources

    repo = repo or DEFAULT_STORE
    if sources.store_kind(repo) == "local" and not os.path.exists(os.path.expanduser(repo)):
        raise FileNotFoundError(f"no cube at {repo}: build one with build.py, or set ECMWF_CUBE_STORE "
                                "(see the README)")
    creds = icechunk.containers_credentials(
        {prefix: sources.chunk_credentials(source) for source, prefix in sources.PREFIXES.items()})
    return icechunk.Repository.open(sources.cube_storage(repo),
                                    config=repo_config(max_concurrent_requests),
                                    authorize_virtual_chunk_access=creds)


def open_cube(group: str = "pl", repo: str | None = None, branch: str = "main",
              snapshot_id: str | None = None, max_concurrent_requests: int = 8,
              tries: int = 8, **open_kwargs) -> xr.Dataset:
    """Open group "pl" or "sfc" as a lazy xarray Dataset.

    repo: where the cube is (default DEFAULT_STORE: $ECMWF_CUBE_STORE, else the local build):
          a local path, "s3://bucket/prefix", or a read-only https:// URL.
    snapshot_id: open a specific commit instead of the tip of `branch` (reproducible reads).
    max_concurrent_requests: lower it if reads keep backing off; raise it carefully.
    open_kwargs: passed to xarray.open_zarr (e.g. chunks={} for dask).
    """
    import gribberish  # noqa: F401  (fails early, with a clear message, if the codec is missing)

    r = open_repo(repo, max_concurrent_requests)
    session = (r.readonly_session(snapshot_id=snapshot_id) if snapshot_id
               else r.readonly_session(branch))
    store = RetryingStore(session.store, tries=tries)
    return xr.open_zarr(store, group=group, consolidated=False, zarr_format=3, **open_kwargs)


def accumulation_over(da: xr.DataArray) -> xr.DataArray:
    """Per-interval amounts from a field accumulated since init_time (tp, cp, sf, ssr, ...):
    the difference between consecutive lead times (3 h, then 6 h after 144 h)."""
    return da.diff("lead_time", label="upper")
