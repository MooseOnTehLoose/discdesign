#!/bin/sh
# Build discdesign as a Flatpak from this working tree and install it for the current user.
#   ./flatpak/build.sh           build + install
#   ./flatpak/build.sh bundle    also write discdesign.flatpak (a single installable file)
# Needs: flatpak install --user flathub org.gnome.Sdk//51 org.gnome.Platform//51 org.flatpak.Builder
set -e
ID=io.github.MooseOnTehLoose.discdesign
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"
if command -v flatpak-builder >/dev/null; then FB=flatpak-builder; else FB="flatpak run org.flatpak.Builder"; fi
$FB --user --install --force-clean --disable-rofiles-fuse --repo=repo build-dir $ID.yml
if [ "$1" = bundle ]; then
  flatpak build-bundle repo "$HERE/../discdesign.flatpak" $ID \
    --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo
  echo "Wrote $(cd "$HERE/.." && pwd)/discdesign.flatpak"
fi
echo "Run with: flatpak run $ID"
