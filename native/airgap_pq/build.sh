#!/bin/sh
# Builds libairgap_pq as a shared library for this machine (Linux or macOS),
# for the tests: the Android APK builds the same sources with CMake
# (CMakeLists.txt). Usage: native/airgap_pq/build.sh OUTPUT_FILE
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out=${1:?usage: build.sh OUTPUT_FILE}
cc=${CC:-cc}
mkdir -p "$(dirname "$out")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
flags="-O2 -std=c99 -fPIC -fvisibility=hidden -Wall -Wextra -DMLD_CONFIG_PARAMETER_SET=65 -DMLK_CONFIG_PARAMETER_SET=768 -DMLD_CONFIG_NAMESPACE_PREFIX=agdsa -DMLK_CONFIG_NAMESPACE_PREFIX=agkem"
inc="-I$here/vendor/mldsa -I$here/vendor/mlkem"
"$cc" $flags -I"$here/vendor/mldsa" -c "$here/vendor/mldsa/mldsa_native.c" -o "$tmp/mldsa.o"
"$cc" $flags -I"$here/vendor/mlkem" -c "$here/vendor/mlkem/mlkem_native.c" -o "$tmp/mlkem.o"
"$cc" $flags $inc -D_DEFAULT_SOURCE -c "$here/airgap_pq.c" -o "$tmp/airgap_pq.o"
"$cc" -shared "$tmp/mldsa.o" "$tmp/mlkem.o" "$tmp/airgap_pq.o" -o "$out"
