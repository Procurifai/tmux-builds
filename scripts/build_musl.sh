#!/usr/bin/env bash
set -euo pipefail

if [[ -z "${PREFIX:-}" ]]; then
    echo "Error: PREFIX must be set" >&2
    exit 1
fi

if [[ -z "${MUSL_VERSION:-}" ]]; then
    echo "Error: MUSL_VERSION must be set" >&2
    exit 1
fi

SCRIPTDIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p "$PREFIX/src"
cd "$PREFIX/src"
"${SCRIPTDIR}/fetch_musl.sh"
tar xzf "musl-${MUSL_VERSION}.tar.gz"
cd "musl-${MUSL_VERSION}"

./configure \
    --enable-gcc-wrapper \
    --disable-shared \
    --prefix="${PREFIX}"

make -j$(nproc)
make install

rm -rf "$PREFIX/src"
