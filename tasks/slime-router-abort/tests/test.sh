#!/bin/sh
set -u
workspace=${BENCH_WORKSPACE:-/workspace}
log_dir=${BENCH_LOG_DIR:-/logs/verifier}
test_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir -p "$log_dir"
printf '0\n' > "$log_dir/reward.txt"
cd "$workspace" || exit 2
export PYTHONPATH="$workspace${PYTHONPATH:+:$PYTHONPATH}"
python -m pytest -q -p no:cacheprovider "$test_dir/test_router_abort.py" --junitxml="$log_dir/junit.xml"
status=$?
if [ "$status" -eq 0 ]; then
  printf '1\n' > "$log_dir/reward.txt"
fi
exit "$status"
