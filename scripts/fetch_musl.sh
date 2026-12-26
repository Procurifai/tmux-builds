#!/usr/bin/env bash
# Download musl-${MUSL_VERSION}.tar.gz into the current directory and check it against MUSL_SHA256.
#
# musl.libc.org is the one upstream host, and it goes down (2026-12-26: timeouts from GitHub's
# runners). Alpine's and Debian's archives serve the same release tarball; the pinned checksum
# makes every source give the same bytes or none. MUSL_SHA256 in versions.env moves with MUSL_VERSION.
set -euo pipefail

SCRIPTDIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPTDIR}/../versions.env"

tarball="musl-${MUSL_VERSION}.tar.gz"
for url in \
    "https://musl.libc.org/releases/${tarball}" \
    "https://distfiles.alpinelinux.org/distfiles/v3.21/${tarball}" \
    "https://deb.debian.org/debian/pool/main/m/musl/musl_${MUSL_VERSION}.orig.tar.gz"; do
    if wget -q --timeout=30 --tries=2 -O "$tarball" "$url"; then
        echo "${MUSL_SHA256}  ${tarball}" | sha256sum -c -
        echo "musl ${MUSL_VERSION} from ${url}"
        exit 0
    fi
    echo "musl ${MUSL_VERSION}: ${url} did not answer, trying the next source" >&2
done
echo "Error: musl ${MUSL_VERSION} could not be downloaded from any source" >&2
exit 1
