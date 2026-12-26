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
# shellcheck source=/dev/null
source "${SCRIPTDIR}/../versions.env"

mkdir -p "$PREFIX/src"
cd "$PREFIX/src"
# musl.libc.org is the one upstream host, and it goes down (2026-12-26: timeouts from GitHub's
# runners). Alpine's and Debian's archives serve the same release tarball; the pinned checksum
# makes every source give the same bytes or none.
tarball="musl-${MUSL_VERSION}.tar.gz"
fetched=""
for url in \
    "https://musl.libc.org/releases/${tarball}" \
    "https://distfiles.alpinelinux.org/distfiles/v3.21/${tarball}" \
    "https://deb.debian.org/debian/pool/main/m/musl/musl_${MUSL_VERSION}.orig.tar.gz"; do
    if wget --timeout=30 --tries=2 -O "$tarball" "$url"; then
        fetched="$url"
        break
    fi
done
if [[ -z "$fetched" ]]; then
    echo "Error: musl ${MUSL_VERSION} could not be downloaded from any source" >&2
    exit 1
fi
# MUSL_SHA256 in versions.env moves with MUSL_VERSION.
echo "${MUSL_SHA256}  ${tarball}" | sha256sum -c -
echo "musl ${MUSL_VERSION} from ${fetched}"
tar xzf "$tarball"
cd "musl-${MUSL_VERSION}"

./configure \
    --enable-gcc-wrapper \
    --disable-shared \
    --prefix="${PREFIX}"

make -j$(nproc)
make install

rm -rf "$PREFIX/src"
