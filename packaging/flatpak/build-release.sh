#!/bin/sh
# Builds the Flatpak of a release into scratch/flatpak/repo, for publishing on
# the Digitalku remote. It installs nothing, and it refuses to build anything
# but a tagged release: a clean working tree whose HEAD is the tag v<version>.
#
# Publishing is the next step, from the digitalku-flatpak repository; its
# RELEASING.md has the whole sequence.
set -eu

app=com.digitalku.subberconverter
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
out="$root/scratch/flatpak"
cd "$root"

die() { printf 'build-release.sh: %s\n' "$*" >&2; exit 1; }

version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' subberconverter/__init__.py)
tag="v$version"

[ -z "$(git status --porcelain)" ] ||
  die "the working tree has changes; a release is built from a commit"
git rev-parse -q --verify "refs/tags/$tag" >/dev/null ||
  die "there is no tag $tag for the version in subberconverter/__init__.py"
[ "$(git rev-parse HEAD)" = "$(git rev-parse "$tag^{commit}")" ] ||
  die "HEAD is not $tag; check the tag out, or tag this commit"
grep -q "<release version=\"$version\"" "packaging/flatpak/$app.metainfo.xml" ||
  die "the metainfo has no <release version=\"$version\">"

flatpak run --no-documents-portal org.flatpak.Builder --user --force-clean --disable-rofiles-fuse \
  --state-dir="$out/state" --repo="$out/repo" --subject="SubberConverter $version ($tag)" \
  "$out/build" "$root/packaging/flatpak/$app.yml"

printf '\nBuilt SubberConverter %s in %s\n' "$version" "$out/repo"
printf 'Next, in digitalku-flatpak:\n  scripts/publish.sh --subject "SubberConverter %s" %s %s\n' \
  "$version" "$app" "$out/repo"
