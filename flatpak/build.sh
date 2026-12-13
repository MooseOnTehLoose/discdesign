#!/bin/sh
# Build discdesign as a Flatpak from this working tree and install it for the current user.
#   ./flatpak/build.sh           build + install
#   ./flatpak/build.sh bundle    also write dist/: the bundle (a single installable file) and the
#                                source of the GPL software in it, which goes with every copy
#   ./flatpak/build.sh release   bundle, then publish dist/ as GitHub release v<version> (needs gh,
#                                a clean working tree, and main pushed). Extra notes, if any, are
#                                read from flatpak/release-notes.md and put above the generated ones.
# Needs: flatpak install --user flathub org.gnome.Sdk//51 org.gnome.Platform//51 org.flatpak.Builder
set -e
ID=io.github.MooseOnTehLoose.discdesign
REPO=MooseOnTehLoose/discdesign
# GPL modules of the manifest whose source must go with the bundle: "<file name prefix>|<license>|<what it does>"
GPL="cdrdao-|GPL-2.0|writes the CD
mutagen-|GPL-2.0-or-later|reads the audio tags"
HERE="$(cd "$(dirname "$0")" && pwd)"
TOP="$(cd "$HERE/.." && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$TOP/discdesign/__init__.py")"
DIST="$TOP/dist"
BUNDLE="discdesign-$VERSION-x86_64.flatpak"
cd "$HERE"

if [ "$1" = release ]; then
  command -v gh >/dev/null || { echo "release needs the GitHub CLI (gh)"; exit 1; }
  [ -z "$(git -C "$TOP" status --porcelain)" ] || { echo "Commit or stash your changes first: the release is built from HEAD."; exit 1; }
  git -C "$TOP" fetch -q origin
  [ "$(git -C "$TOP" rev-parse HEAD)" = "$(git -C "$TOP" rev-parse origin/main)" ] ||
    { echo "HEAD isn't origin/main: push first, so the release tag points at what was built."; exit 1; }
  if gh release view "v$VERSION" -R "$REPO" >/dev/null 2>&1; then
    echo "Release v$VERSION already exists: raise __version__ in discdesign/__init__.py (and pyproject.toml, metainfo)."
    exit 1
  fi
fi

if command -v flatpak-builder >/dev/null; then FB=flatpak-builder; else FB="flatpak run org.flatpak.Builder"; fi
$FB --user --install --force-clean --disable-rofiles-fuse --repo=repo build-dir $ID.yml

if [ "$1" = bundle ] || [ "$1" = release ]; then
  rm -rf "$DIST"
  mkdir -p "$DIST"
  flatpak build-bundle repo "$DIST/$BUNDLE" $ID \
    --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo
  # The GPL sources: the exact files this build used, found in flatpak-builder's download cache
  # (kept by checksum) and checked against the checksums pinned in the manifest.
  GPL="$GPL" python3 - "$ID.yml" .flatpak-builder/downloads "$DIST" <<'EOF'
import hashlib, os, re, shutil, sys
manifest, cache, dist = sys.argv[1:]
pins = re.findall(r"url:\s*(\S+)\s*\n\s*sha256:\s*([0-9a-f]{64})", open(manifest).read())
rows = []
for line in os.environ["GPL"].splitlines():
    prefix, lic, what = line.split("|")
    hits = [(u, h) for u, h in pins if u.rsplit("/", 1)[1].startswith(prefix)]
    if len(hits) != 1:
        sys.exit(f"expected one {prefix}* source in {manifest}, found {len(hits)}")
    url, sha = hits[0]
    name = url.rsplit("/", 1)[1]
    src = os.path.join(cache, sha, name)
    if hashlib.sha256(open(src, "rb").read()).hexdigest() != sha:
        sys.exit(f"{src} doesn't match the manifest's sha256")
    shutil.copy(src, os.path.join(dist, name))
    rows.append(f"| {name.split('-')[0]} {name.split('-')[1].removesuffix('.tar.bz2').removesuffix('.tar.gz').removesuffix('.tar.xz')}"
                f" ({what}) | {lic} | `{name}` |")
open(os.path.join(dist, "gpl-sources.md"), "w").write("\n".join(rows) + "\n")
EOF
  (cd "$DIST" && sha256sum -- * | grep -v gpl-sources.md > SHA256SUMS)
  echo "Wrote $DIST:"
  ls -1 "$DIST" | sed 's/^/  /'
fi

if [ "$1" = release ]; then
  NOTES="$DIST/notes.md"
  { [ -f "$HERE/release-notes.md" ] && cat "$HERE/release-notes.md" && echo
    cat <<EOF
## Install the Flatpak (x86_64)

Needs the GNOME 51 runtime from Flathub:

\`\`\`bash
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --user $BUNDLE
flatpak run $ID
\`\`\`

SHA-256 checksums are in \`SHA256SUMS\`.

## Licenses

Disc Design itself is MIT licensed. The Flatpak also contains GPL software, whose source is attached to this release:

| In the Flatpak | License | Source attached |
|---|---|---|
EOF
    cat "$DIST/gpl-sources.md"
    cat <<EOF

These are the exact files the Flatpak was built from; their SHA-256 checksums are pinned in [the Flatpak manifest](https://github.com/$REPO/blob/v$VERSION/flatpak/$ID.yml). Their license texts are inside the Flatpak under \`share/licenses\` and the Python packages' \`dist-info\` folders. The other Python packages are under permissive licenses. The GNOME runtime isn't part of the bundle: it comes from Flathub.
EOF
  } > "$NOTES"
  ASSETS="$DIST/$BUNDLE $DIST/SHA256SUMS"
  for f in "$DIST"/*; do
    case "$f" in *.flatpak|*/SHA256SUMS|*.md) ;; *) ASSETS="$ASSETS $f" ;; esac
  done
  # shellcheck disable=SC2086
  gh release create "v$VERSION" $ASSETS -R "$REPO" --target main \
    --title "Disc Design $VERSION" --notes-file "$NOTES"
fi
echo "Run with: flatpak run $ID"
