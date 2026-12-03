#!/usr/bin/env python3
"""Delete cube history older than N days: expired snapshots and the files only they use.

Each update (build.py --update) writes a new snapshot with a complete new set of manifests
(~16.5 MB) and keeps the old ones, so readers can finish with, or pin, an older version.
This trims that history.

Kept: every snapshot that was the current one (the tip of main) at any time in the last
--keep-days days. That always includes the newest snapshot however old it is, and the one it
replaced even if that was written long ago, so a reader who opened the cube just before an
update can't have its manifests deleted underneath it.

Then Icechunk's garbage collection deletes manifests, snapshots, transaction logs and chunks
that no kept snapshot refers to, and only files written before the oldest kept snapshot.

The cube is $ECMWF_CUBE_STORE (else the local default) unless --repo says otherwise, and the
history kept is $ECMWF_CUBE_KEEP_DAYS days (default 7) unless --keep-days says otherwise.

Examples:
    python cleanup.py --dry-run
    python cleanup.py --keep-days 7
    python cleanup.py --repo s3://my-bucket/ifs-0p1-oper
"""
import argparse
import datetime as dt
import os
import sys

from ecmwf_cube import DEFAULT_STORE, open_repo


def plan(snapshots, keep_days, now):
    """snapshots: main's ancestry, newest first. Returns (kept, expired, cutoff)."""
    cutoff = now - dt.timedelta(days=keep_days)
    kept = [snapshots[0]]  # the tip: always kept
    for older, newer in zip(snapshots[1:], snapshots):
        # `older` was current until `newer` was written
        if newer.written_at > cutoff:
            kept.append(older)
        else:
            break
    # the root ("Repository initialized", empty) is never expired by Icechunk: leave it out
    expired = [x for x in snapshots[len(kept):] if x is not snapshots[-1]]
    return kept, expired, cutoff


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("--repo", default=DEFAULT_STORE,
                    help=f"cube: a local path or s3://bucket/prefix (default {DEFAULT_STORE})")
    keep = float(os.environ.get("ECMWF_CUBE_KEEP_DAYS") or 7)
    ap.add_argument("--keep-days", type=float, default=keep, help=f"history to keep (default {keep:g})")
    ap.add_argument("--dry-run", action="store_true", help="report what would be deleted, delete nothing")
    a = ap.parse_args()
    if a.repo.startswith(("https://", "http://")):
        sys.exit("an https:// cube is read-only: use its s3:// address (with credentials) to clean up")

    repo = open_repo(a.repo)
    now = dt.datetime.now(dt.timezone.utc)
    snaps = list(repo.ancestry(branch="main"))
    kept, expired, cutoff = plan(snaps, a.keep_days, now)
    print(f"{a.repo}: {len(snaps)} snapshots on main; keeping {a.keep_days:g} days (current since "
          f"{cutoff:%Y-%m-%d %H:%MZ}) -> keep {len(kept)}, expire {len(expired)}")
    for s in snaps:
        mark = "expire" if s in expired else ("root  " if s is snaps[-1] else "keep  ")
        print(f"  {mark} {s.id} {s.written_at:%Y-%m-%d %H:%MZ}  {s.message}")

    if not expired:
        print("nothing to delete")
        return
    if a.dry_run:
        print(f"dry run: would expire {len(expired)} snapshot(s), then delete the files only they use")
        return
    oldest_kept = kept[-1].written_at
    # expire everything written before the oldest snapshot we keep, then delete what's unused
    gone = repo.expire_snapshots(older_than=oldest_kept)
    print(f"expired {len(gone)} snapshot(s)")
    gc = repo.garbage_collect(oldest_kept)
    print(f"deleted: {gc.snapshots_deleted} snapshots, {gc.manifests_deleted} manifests, "
          f"{gc.transaction_logs_deleted} transaction logs, {gc.chunks_deleted} chunks, "
          f"{gc.attributes_deleted} attribute files; {gc.bytes_deleted / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
