#!/bin/sh
set -eu
cd "${BENCH_WORKSPACE:-/workspace}"
git apply /solution/reference.patch
