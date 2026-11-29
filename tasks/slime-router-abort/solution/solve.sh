#!/bin/sh
set -eu
cd "${BENCH_WORKSPACE:-/workspace}"
solution_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
git apply "$solution_dir/reference.patch"
