#!/bin/sh
# Builds the Flatpak from this checkout's working tree and installs it for the
# user from the remote `subberconverter-local`. A release is built by
# build-release.sh instead.
set -eu

app=com.digitalku.subberconverter
root=$(cd "$(dirname "$0")/../.." && pwd)
out="$root/scratch/flatpak"

flatpak run --no-documents-portal org.flatpak.Builder --user --force-clean --disable-rofiles-fuse \
  --state-dir="$out/state" --repo="$out/local-repo" \
  "$out/build" "$root/packaging/flatpak/$app.yml"

flatpak --user remote-add --if-not-exists --no-gpg-verify subberconverter-local "$out/local-repo"
flatpak --user install -y --noninteractive --reinstall subberconverter-local $app
