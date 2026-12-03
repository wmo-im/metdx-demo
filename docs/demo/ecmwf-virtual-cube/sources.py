"""Where the ECMWF open-data GRIB2 files are read from: the AWS bucket or its Azure copy.

The same files, with identical .index sidecars and byte offsets, are published in two places:

  s3     s3://ecmwf-forecasts (AWS Open Data, eu-central-1): anonymous, but the bucket answers
         with SlowDown (503) under load, at times to almost every request.
  azure  az://ecmwf on the ai4edataeuwest storage account (Microsoft Planetary Computer, West
         Europe): needs a free, read-only SAS token, which expires after about an hour. Both
         obstore and Icechunk renew it automatically from the Planetary Computer token API.
         The token API rate-limits anonymous callers (HTTP 429), so a token is reused until
         shortly before it expires, shared between processes through a small cache file.

A cube's chunk references name one source (s3://... or az://...), so each source has its own
cube. The default is azure (ECMWF_CUBE_SOURCE), because the S3 bucket throttles.

The second half of this module is about where the cube itself is stored (cube_storage).
"""
from __future__ import annotations

import datetime
import json
import os
import random
import time
import urllib.error
import urllib.request
from pathlib import Path

S3_BUCKET, S3_REGION = "ecmwf-forecasts", "eu-central-1"
AZ_ACCOUNT, AZ_CONTAINER = "ai4edataeuwest", "ecmwf"
PC_TOKEN_API = f"https://planetarycomputer.microsoft.com/api/sas/v1/token/{AZ_ACCOUNT}/{AZ_CONTAINER}"

S3_ENDPOINT = f"https://s3.{S3_REGION}.amazonaws.com"
PREFIXES = {"s3": f"s3://{S3_BUCKET}/", "azure": f"az://{AZ_CONTAINER}/"}


def obstore_store(source: str):
    """An obstore store for listing and reading the .index files."""
    if source == "s3":
        from obstore.store import S3Store
        # explicit endpoint: obstore would otherwise take AWS_ENDPOINT_URL from the environment,
        # which may be set for the bucket the cube is stored in
        return S3Store(S3_BUCKET, region=S3_REGION, endpoint=S3_ENDPOINT, skip_signature=True)
    if source == "azure":
        from obstore.auth.planetary_computer import PlanetaryComputerCredentialProvider
        from obstore.store import AzureStore
        return AzureStore(credential_provider=PlanetaryComputerCredentialProvider(
            account_name=AZ_ACCOUNT, container_name=AZ_CONTAINER))
    raise ValueError(f"unknown source {source!r}: use 's3' or 'azure'")


# A Planetary Computer SAS token is a free, read-only token for public data. It's cached here
# (owner-only file) so every cube a notebook or script opens in the next hour shares one.
SAS_CACHE = Path(os.environ.get("XDG_CACHE_HOME", "~/.cache")).expanduser() / "ecmwf-virtual-cube" / "pc-sas.json"
SAS_MARGIN = datetime.timedelta(minutes=10)   # renew this long before expiry


def _sas_expiry(d):
    return datetime.datetime.fromisoformat(d["msft:expiry"].replace("Z", "+00:00"))


def _fetch_sas(tries: int = 6):
    """A new token from the token API, retrying on HTTP 429 (rate limit) and 5xx."""
    req = urllib.request.Request(PC_TOKEN_API, headers={"User-Agent": "ecmwf-virtual-cube/1"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if attempt == tries - 1 or not (e.code == 429 or e.code >= 500):
                raise
            wait = float(e.headers.get("Retry-After") or 0) or min(60, 2 * 2 ** attempt)
            time.sleep(wait * (0.75 + random.random() / 2))


def planetary_computer_token() -> dict:
    """{"token": ..., "msft:expiry": ...}: the cached token if it has time left, else a new one."""
    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        d = json.loads(SAS_CACHE.read_text())
        if _sas_expiry(d) - now > SAS_MARGIN:
            return d
    except (OSError, ValueError, KeyError):
        pass
    d = _fetch_sas()
    try:
        SAS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SAS_CACHE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"token": d["token"], "msft:expiry": d["msft:expiry"]}))
        os.chmod(tmp, 0o600)
        os.replace(tmp, SAS_CACHE)
    except OSError:
        pass   # no cache: still works, just fetches more often
    return d


def _planetary_computer_sas():
    import icechunk
    d = planetary_computer_token()
    # renew before expiry, so no read starts with a token about to expire
    return icechunk.AzureRefreshableCredential.SasToken(d["token"], expires_after=_sas_expiry(d) - SAS_MARGIN)


def virtual_chunk_container(source: str):
    """The Icechunk virtual chunk container for a source's prefix."""
    import icechunk
    if source == "s3":
        return icechunk.VirtualChunkContainer(
            PREFIXES["s3"], icechunk.s3_store(region=S3_REGION, endpoint_url=S3_ENDPOINT, anonymous=True))
    if source == "azure":
        return icechunk.VirtualChunkContainer(
            PREFIXES["azure"], icechunk.ObjectStoreConfig.Azure({"account": AZ_ACCOUNT}))
    raise ValueError(f"unknown source {source!r}: use 's3' or 'azure'")


def chunk_credentials(source: str):
    """Credentials Icechunk uses to read a source's virtual chunks."""
    import icechunk
    if source == "s3":
        return icechunk.s3_anonymous_credentials()
    if source == "azure":
        return icechunk.azure_refreshable_credentials(_planetary_computer_sas)
    raise ValueError(f"unknown source {source!r}: use 's3' or 'azure'")


# --- Where the cube itself is stored ----------------------------------------------------------
# A cube is small (references only, ~20 MB for a few weeks of runs). It can be stored:
#   - in a local folder (the default: see ecmwf_cube.DEFAULT_STORE);
#   - in any S3-compatible bucket, as s3://bucket/prefix: AWS S3, Cloudflare R2, MinIO, ...
#     Credentials and endpoint come from the standard AWS environment variables:
#       AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY (and AWS_SESSION_TOKEN if needed)
#       AWS_REGION or AWS_DEFAULT_REGION   (default "auto" with a custom endpoint, as R2 expects)
#       AWS_ENDPOINT_URL                   (for non-AWS stores, e.g. https://<account>.r2.cloudflarestorage.com)
#       AWS_S3_FORCE_PATH_STYLE=true       (for stores that need path-style URLs, e.g. MinIO)
#   - read-only over HTTP(S), as https://host/prefix: a bucket published on the web.


def store_kind(url: str) -> str:
    """'s3', 'http' or 'local' for a cube location."""
    if url.startswith("s3://"):
        return "s3"
    if url.startswith(("https://", "http://")):
        return "http"
    if "://" in url:
        raise ValueError(f"unsupported cube location {url!r}: use a local path, s3://bucket/prefix "
                         "or an https:// address")
    return "local"


def parse_s3_url(url: str) -> tuple[str, str]:
    """'s3://bucket/prefix' -> (bucket, prefix)."""
    bucket, _, prefix = url.removeprefix("s3://").partition("/")
    if not bucket or not prefix.strip("/"):
        raise ValueError(f"{url!r}: give a bucket and a prefix, e.g. s3://my-bucket/ifs-0p1-oper")
    return bucket, prefix.strip("/")


def s3_settings() -> dict:
    """Endpoint, region and addressing for s3:// cubes, from the standard AWS environment variables."""
    endpoint = os.environ.get("AWS_ENDPOINT_URL") or None
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or ("auto" if endpoint else None)
    path_style = os.environ.get("AWS_S3_FORCE_PATH_STYLE", "").lower() in ("1", "true", "yes")
    return {"endpoint": endpoint, "region": region, "path_style": path_style}


def cube_storage(url: str):
    """Icechunk storage for a cube: a local path, s3://bucket/prefix or a read-only https:// URL."""
    import icechunk
    kind = store_kind(url)
    if kind == "local":
        return icechunk.local_filesystem_storage(os.path.abspath(os.path.expanduser(url)))
    if kind == "http":
        return icechunk.http_storage(url.rstrip("/"))
    bucket, prefix = parse_s3_url(url)
    s = s3_settings()
    return icechunk.s3_storage(bucket=bucket, prefix=prefix, region=s["region"], endpoint_url=s["endpoint"],
                               allow_http=bool(s["endpoint"] and s["endpoint"].startswith("http://")),
                               force_path_style=s["path_style"], from_env=True)


def s3_object_store(bucket: str):
    """An obstore store for writing single objects (the landing page) to an s3:// cube's bucket."""
    from obstore.store import S3Store
    s = s3_settings()
    kw = {k: v for k, v in (("endpoint", s["endpoint"]), ("region", s["region"]),
                             ("access_key_id", os.environ.get("AWS_ACCESS_KEY_ID")),
                             ("secret_access_key", os.environ.get("AWS_SECRET_ACCESS_KEY")),
                             ("token", os.environ.get("AWS_SESSION_TOKEN"))) if v}
    if s["path_style"]:
        kw["virtual_hosted_style_request"] = False
    if s["endpoint"] and s["endpoint"].startswith("http://"):
        kw["client_options"] = {"allow_http": True}
    return S3Store(bucket, **kw)
