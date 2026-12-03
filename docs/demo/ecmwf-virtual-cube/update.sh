#!/usr/bin/env bash
# Build or update the cube, then tidy and check it: the same steps as the GitHub workflow template
# (github-workflow/update-cube.yml), run on this computer.
#
#   1. build.py       add any new complete runs (and drop runs before the start date) as one commit;
#                     stops early if nothing has changed. Creates the cube if there isn't one.
#   2. cleanup.py     after an update, delete history older than KEEP_DAYS days
#   3. landing.py     after an update, regenerate the landing page (only if ECMWF_CUBE_PUBLIC_URL is set)
#   4. smoke_test.py  read the cube as a user would (and landing.py --check, if published)
#
# Configuration: environment variables (see README):
#   ECMWF_CUBE_STORE       where the cube is (default: data/ifs-0p1-oper.icechunk in this folder);
#                          s3://bucket/prefix needs AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY and,
#                          for non-AWS stores, AWS_ENDPOINT_URL
#   ECMWF_CUBE_SOURCE      azure (default) or s3
#   ECMWF_CUBE_START       first run date (default: 7 days ago)
#   ECMWF_CUBE_KEEP_DAYS   history to keep after an update (default 7)
#   ECMWF_CUBE_PUBLIC_URL  the cube's public https:// address, if it is published
#
# Don't run two updates of the same cube at once (for example this and the GitHub workflow).
#
# Usage: ./update.sh [--force] [--start YYYY-MM-DD] [--keep-days N] [--no-check]
#   --force       rebuild and commit even if there are no new runs
#   --start       first run date to include (overrides ECMWF_CUBE_START)
#   --keep-days   history to keep after an update (overrides ECMWF_CUBE_KEEP_DAYS)
#   --no-check    skip step 4
set -euo pipefail
cd "$(dirname "$0")"

FORCE=false; CHECK=true; START="${ECMWF_CUBE_START:-}"; KEEP_DAYS="${ECMWF_CUBE_KEEP_DAYS:-7}"
while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=true ;;
    --start) START="${2:?--start needs a date}"; shift ;;
    --keep-days) KEEP_DAYS="${2:?--keep-days needs a number}"; shift ;;
    --no-check) CHECK=false ;;
    -h|--help) sed -n '2,/^set -e/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
[ -z "$START" ] || [[ "$START" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "--start must be YYYY-MM-DD, got: $START" >&2; exit 2; }
[[ "$KEEP_DAYS" =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "--keep-days must be a number, got: $KEEP_DAYS" >&2; exit 2; }

PY="${PYTHON:-.venv/bin/python}"
[ -x "$PY" ] || command -v "$PY" >/dev/null || { echo "no $PY: create the venv first (see README), or set PYTHON" >&2; exit 1; }
export PYTHONUNBUFFERED=1
quiet() { grep -vE '^\s*$|WARN|at icechunk' || true; }
LOG=$(mktemp); trap 'rm -f "$LOG"' EXIT
t0=$SECONDS

echo "== 1. build"
args=(--update); $FORCE || args+=(--skip-unchanged); [ -z "$START" ] || args+=(--start "$START")
set +e
"$PY" build.py "${args[@]}" 2>&1 | quiet | tee "$LOG"
status=${PIPESTATUS[0]}
set -e
[ "$status" -eq 0 ] || { echo "build FAILED (exit $status)" >&2; exit "$status"; }

if grep -q '^wrote ' "$LOG"; then
  echo; echo "== 2. clean-up: keep $KEEP_DAYS days"
  "$PY" cleanup.py --keep-days "$KEEP_DAYS" 2>&1 | quiet
  if [ -n "${ECMWF_CUBE_PUBLIC_URL:-}" ]; then
    echo; echo "== 3. landing page"
    "$PY" landing.py 2>&1 | quiet
  else
    echo; echo "== 3. landing page: skipped (ECMWF_CUBE_PUBLIC_URL isn't set)"
  fi
else
  echo; echo "== 2-3. nothing new written: no clean-up or landing page update"
fi

if $CHECK; then
  echo; echo "== 4. check the cube"
  if [ -n "${ECMWF_CUBE_PUBLIC_URL:-}" ]; then
    "$PY" smoke_test.py --no-map --repo "$ECMWF_CUBE_PUBLIC_URL" 2>&1 | quiet
    "$PY" landing.py --check 2>&1 | quiet
  else
    "$PY" smoke_test.py --no-map 2>&1 | quiet
  fi
fi
echo; echo "done in $(( (SECONDS - t0) / 60 )) min $(( (SECONDS - t0) % 60 )) s"
