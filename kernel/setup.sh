#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
set -eu

if [ "$#" -lt 1 ] || [ "$#" -gt 3 ]; then
    echo 'Usage: kernel/setup.sh WORKSPACE [COMMON_ARCHIVE [WLAN_CHECKOUT]]' >&2
    exit 2
fi

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$here/sources.conf"
mkdir -p "$1"
workspace=$(realpath "$1")
if [ -e "$workspace/kernel" ] || [ -e "$workspace/wlan" ]; then
    echo 'Use a workspace without kernel or wlan directories.' >&2
    exit 2
fi

stage=$(mktemp -d "$workspace/.setup.XXXXXX")
trap 'rm -rf -- "$stage"' EXIT
trap 'exit 1' HUP INT TERM
archive=${2:-$stage/common.tar.gz}
wlan_source=${3:-$WLAN_URL}
if [ "$#" -lt 2 ]; then
    curl -fL "$COMMON_URL/+archive/$COMMON_COMMIT.tar.gz" -o "$archive"
    sha256sum "$archive"
else
    checksum=$(sha256sum "$archive")
    digest=${checksum%% *}
    case " $COMMON_ARCHIVE_SHA256S " in
        *" $digest "*) printf '%s\n' "$checksum" ;;
        *) echo 'Unrecognized local kernel archive. Omit it to fetch the pinned commit.' >&2; exit 2 ;;
    esac
fi
mkdir "$stage/kernel"
tar -xzf "$archive" -C "$stage/kernel"
test -f "$stage/kernel/Makefile"

git init -q "$stage/wlan"
git -C "$stage/wlan" config core.autocrlf false
git -C "$stage/wlan" fetch --depth=1 "$wlan_source" "$WLAN_COMMIT"
git -C "$stage/wlan" checkout --detach "$WLAN_COMMIT"
while IFS= read -r patch; do
    git -C "$stage/wlan" apply --whitespace=nowarn "$here/patches/$patch"
done < "$here/patches/series"

mv "$stage/kernel" "$stage/wlan" "$workspace/"
