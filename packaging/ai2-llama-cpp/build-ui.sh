#!/bin/bash
# Build the chat page llama-server serves (AI-2 Chat (Browser)) from llama.cpp's
# own sources, WITHOUT sharing to Hugging Face.
#
#   packaging/ai2-llama-cpp/build-ui.sh            the _tag of the PKGBUILD
#   packaging/ai2-llama-cpp/build-ui.sh b12977     another tag
#
# Why. Since llama.cpp v1.1.1 (b12977) the official chat page, the one upstream
# attaches to every release and that this package shipped until 12774-1, has
# "Share to Hugging Face": it uploads a conversation to a dataset on the Hub
# (upstream PR 32608). AI-2 Chat says "Nothing you write leaves this computer",
# so that page has no place here (Rafael, 2026-12-09). AI-2 builds its own from
# the sources, with two switches upstream documents (ui/apps/chat/README.md):
#
#   VITE_PUBLIC_HUGGING_FACE=false  no sharing. Until v1.1.1 a build left it
#       out unless asked; from v1.2.0 (b13368) every build has it unless told
#       otherwise, so it is always said here.
#   VITE_PUBLIC_AGENTIC=false       a chat-only page: no tools, no MCP, no
#       agent loop (Rafael, 2026-12-19). MCP servers are the other way a
#       conversation could leave the computer from this page, and the small
#       models AI-2 runs do not use tools. The local API of llama-server and
#       AI-2's Gopher chat are not touched by this.
#
# Where. In a throwaway Artix container, never in the container that builds the
# packages: the build installs some 500 npm packages and runs their code (vite
# and its plugins), and that must not happen next to the engine that gets
# signed. Their install scripts are not run (npm ci --ignore-scripts), every
# one is pinned by the integrity hash in upstream's package-lock.json, and all
# that leaves the container is one archive of static web files.
#
# Result: llama-<tag>-ui-ai2.tar.gz beside the PKGBUILD, laid out like
# upstream's llama-<tag>-ui.tar.gz. It is committed, and the PKGBUILD pins it
# by SHA-256, because two builds of the same sources differ: SvelteKit stamps
# the time of the build into _app/version.json (upstream's own page has that
# too). After a new _tag: run this, put the checksum it prints into the
# PKGBUILD, delete the archive of the old tag, commit.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
tag=${1:-$(sed -n 's/^_tag=//p' "$here/PKGBUILD")}
[ -n "$tag" ] || { echo "no tag given and none in the PKGBUILD" >&2; exit 1; }
image=${AI2_UI_IMAGE:-artixlinux/artixlinux:latest}
out=$here/llama-$tag-ui-ai2.tar.gz
work=$(mktemp -d "${TMPDIR:-/tmp}/ai2-ui-$tag.XXXXXX")
trap 'rm -rf "$work"' EXIT

echo "== llama.cpp $tag, sources"
git -c advice.detachedHead=false clone -q --depth 1 --branch "$tag" https://github.com/ggml-org/llama.cpp.git "$work/src"
echo "commit $(git -C "$work/src" rev-parse HEAD)"
mkdir "$work/out"

cat > "$work/build.sh" <<EOF
set -eu
pacman -Syu --noconfirm nodejs npm > /tmp/pacman.log 2>&1 || { tail -5 /tmp/pacman.log; exit 1; }
echo "node \$(node --version), npm \$(npm --version)"
cp -a /src/ui /work
cd /work/apps/chat
npm ci --ignore-scripts > /out/npm-ci.log 2>&1 || { tail -20 /out/npm-ci.log; exit 1; }
# the variables upstream's own build sets (scripts/ui-assets.cmake, npm_build)
LLAMA_UI_OUT_DIR=/work/llama-$tag LLAMA_UI_VERSION=$tag LLAMA_BUILD_NUMBER=${tag#b} VITE_PUBLIC_HUGGING_FACE=false VITE_PUBLIC_AGENTIC=false \\
  npm run build > /out/npm-build.log 2>&1 || { tail -20 /out/npm-build.log; exit 1; }
test -f /work/llama-$tag/index.html
cd /work && tar czf /out/ui.tar.gz llama-$tag
chown -R $(id -u):$(id -g) /out
EOF

echo "== building in a throwaway container ($image)"
docker run --rm --memory 6g -v "$work/src:/src:ro" -v "$work/out:/out" -v "$work/build.sh:/build.sh:ro" \
  "$image" bash /build.sh

# The page must not be able to share. These are the marks of the feature in
# upstream's official page: its menu entry and the three Hub calls of an
# upload. One of them here means the switch stopped working upstream. The text
# "Sign in with Hugging Face" was a fifth mark until b12977; from b13368 it is
# also in the dialog that adds an MCP server and stays in a chat-only build as
# text nothing shows, so it no longer tells sharing apart (tests/browser checks
# in a real browser that none of it shows).
mkdir "$work/check" && tar xzf "$work/out/ui.tar.gz" -C "$work/check"
if grep -rlE 'Share to Hugging Face|repos/create|preupload|whoami-v2' "$work/check" >/dev/null; then
  echo "REFUSED: the page built from $tag has sharing to Hugging Face in it:" >&2
  grep -rlE 'Share to Hugging Face|repos/create|preupload|whoami-v2' "$work/check" >&2
  exit 1
fi
test -f "$work/check/llama-$tag/build.json"

# And it must be chat-only in a real browser, also for someone whose browser
# still holds MCP servers from the page of an older tag (ui-check.cjs).
if NODE_PATH=$(npm root -g 2>/dev/null) node -e 'require("playwright")' 2>/dev/null; then
  echo "== checking the page in a browser"
  NODE_PATH=$(npm root -g) node "$here/ui-check.cjs" "$work/check/llama-$tag"
elif [ "${AI2_UI_NO_BROWSER:-}" = 1 ]; then
  echo "NOT CHECKED in a browser (AI2_UI_NO_BROWSER=1): run ui-check.cjs before this page ships" >&2
else
  echo "REFUSED: Node with Playwright is needed to check the page in a browser (npm i -g playwright)," >&2
  echo "or AI2_UI_NO_BROWSER=1 to build without the check and run ui-check.cjs elsewhere" >&2
  exit 1
fi

mv "$work/out/ui.tar.gz" "$out"
echo "== $(basename "$out"): $(stat -c %s "$out") bytes, $(tar tzf "$out" | grep -vc '/$') files"
echo "sha256 $(sha256sum "$out" | cut -d' ' -f1)"
