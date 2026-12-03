# tools

Helpers that are not part of the `ai-2` command. The measurement ones run on an installed AI-2 (or with `PYTHONPATH=.` from this tree) and change nothing on the system.

## sync-pack-catalog.py, before every ai-2 release

The package carries a copy of the community catalog (https://github.com/ProWoos-Devs/ai2-knowledge/blob/main/catalog/community.yml) as `ai2/data/packs.yml`, and a pack installs by name only from that copy, because the package signature is what vouches for the hashes in it. `python3 tools/sync-pack-catalog.py` refreshes the copy from GitHub (or from a working copy given as an argument). Read the diff and commit it, so packs merged since the last release reach `ai-2 knowledge available`. When a pack on the ISO changes, `iso/packs/` has to follow, and `tests/test_iso_profile.py` says so.

## build-pack-signatures.py, run by the catalog sync

`ai2/data/signatures/` holds one small file for every Knowledge Pack in `ai2/data/packs.yml`, its search vectors cut to 768 numbers of one byte each. With them the chat can tell whether a Knowledge Pack that is not on the computer would show a passage for a question, without a download and without asking the search model again. `tools/sync-pack-catalog.py` ends by running `python3 tools/build-pack-signatures.py`, so the one command before a release refreshes the catalog and the signatures. Given a working copy (`python3 tools/sync-pack-catalog.py PATH/catalog/community.yml`) it reads the pack files from `PATH/packs/`, otherwise it downloads them. Each pack file must have the SHA-256, search model and part count of its catalog entry, or nothing is written. Commit the signatures together with the catalog. They are generated files, never edited by hand, and the same input gives the same bytes.

`python3 tools/build-pack-signatures.py --check` reads no pack file and uses no network. It says whether every catalog entry has a signature made from the pack file with that entry's hash. It also says when the vectors in a file are not the ones the file was written with, from the SHA-256 of them in its first line. It exits 0 when the files match and 1 when they do not. An option the tool does not know prints the usage and exits 2 without downloading or writing anything, and `--help` prints what the tool does. `packaging/build-packages.sh` runs it and refuses to build `ai-2` when it fails, and `tests/test_pack.py` holds the same check.

## engine-watch.py, the daily look at llama.cpp and whisper.cpp

`.github/workflows/engine-watch.yml` in the workspace repo runs `python3 tools/engine-watch.py update --run-tests` every day at 06:17 UTC (and from the Actions tab by hand). For each engine it reads the pin in `packaging/ai2-llama-cpp/PKGBUILD` or `packaging/ai2-whisper-cpp/PKGBUILD` and the upstream release GitHub marks as latest, which skips llama.cpp's nightly b-tags. The pin keeps the tag scheme it has: llama.cpp's v1.0.0 is pinned as b12359, the build tag at the same commit, so pacman reads 12359-1 as newer than 10398-1. An epoch would do the same but puts a colon in the package file name, which GitHub release assets (the `[ai2]` repository) do not keep. When the release is newer it pushes branch `engine/llama-cpp` or `engine/whisper-cpp`, one commit from main with `_tag` moved and `pkgrel=1`, runs the unit tests on it and opens or updates one PR. The PR body has the hand gates as a checklist, the release-note lines that name a flag AI-2 passes to the engine, a keyword filter for CPU, x86, removal, rename and GGUF lines, every file that names the old tag, and the release notes.

It never builds, signs or publishes anything. The package build, the ISA gates and RMM-PC stay by hand, as for every engine bump.

What it leaves alone: a release whose PR was closed without merging, and a branch carrying a commit it did not make while that branch has an open PR (it comments there once per release instead) or never had one (the run fails, so the Actions failure email says so). A branch left from a merged or closed PR is started again from main; GitHub keeps that PR's commits. `python3 tools/engine-watch.py check` only prints the pins and the latest releases; `update --dry-run` says what it would do. Both use the GitHub token in `GH_TOKEN` when one is set.

## build-map-region.py, the map data for offline routing

`python3 -I tools/build-map-region.py europe/spain/castilla-y-leon ES --name "Castilla y León"` builds one region's map data for the Valhalla routing package (`packaging/ai2-valhalla`). The build steps are `ai2/mapbuild.py`, the same ones `ai-2 maps build` runs on a user's computer; this tool adds the packing into one file for publication. The first argument is the region's path on Geofabrik's download server, the second the country whose GeoNames place list goes with it. It downloads the OpenStreetMap extract from Geofabrik's folder for the region (`europe/spain/madrid/madrid-latest.osm.pbf`, checked against Geofabrik's md5; a redirect is followed only to the same host and always over https), the region outline and the country's GeoNames file, builds Valhalla's routing data with the tile builder from the pyvalhalla wheel of the same Valhalla version as the package (pinned by sha256, because the package itself routes only), and writes `out/map-<region>-<YYYYMMDD>.tar.zst` with its `.sha256`. The date is the one the OpenStreetMap data was current to, read from the extract's header.

Inside the file, uncompressed: `manifest.json` (sources, dates, hashes, counts, how the build went), `NOTICE.txt` (OpenStreetMap ODbL 1.0 and GeoNames CC BY 4.0 credits), `region.poly`, `places.sqlite` (every GeoNames place of the country, each name and alternate name as a folded search key, and whether the place lies inside the outline) and `tiles.tar`, which Valhalla reads as it is through `mjolnir.tile_extract`. Before writing the file the tool routes on foot between the region's two largest towns from `tiles.tar` alone.

Valhalla's defaults, no admin, timezone or elevation data. Python 3.14 or later, standard library only. The tile build is stopped by its PID when available memory falls under `--min-free-mib` (700 by default), so it can run on a machine that has other work to do; Castilla y León peaks at about 1.1 GiB. Nothing is published: the file goes up as a release asset by hand. `tests/test_map_region.py` covers the parts that need no download.

## geofabrik-regions.py, the outlines for naming a region to build

`python3 -I tools/geofabrik-regions.py` downloads Geofabrik's region index (https://download.geofabrik.de/index-v1.json, about 3.5 MB) and writes `ai2/data/maps/geofabrik-regions.json.gz`: the outline of every region that is not the parent of another (521 on 2026-12-03), simplified to about 1 km, each with the path `build-map-region.py` takes (`europe/spain/madrid`) and its country when it has one. `ai-2 route` names the smallest of them that holds a place no map region covers. Given a saved index as its argument it uses no network; the same index gives the same bytes. Commit the file when Geofabrik adds or splits regions. Standard library only.

## spec-ab.sh

A/B of generation speed without and with self-speculative decoding on Qwen3.5 0.8B (the catalog's `spec_type_measured` note came from it).

## moe-bench.py, the small mixture-of-experts candidates

From the 2026-09-14 review, item 6. Small MoE models (Granite 4.0 H-Tiny, 7B total / 1B active, Apache 2.0; LFM2.5-8B-A1B, 8.3B / 1.5B active, LFM Open License) decode at roughly the speed of a dense model of their active size while carrying 3 to 4B-class quality, in the RAM of the cataloged 7B. Whether that helps a real Standard or Creator machine is a measurement, not an estimate, so the order is measurement first, catalog entry second.

Procedure:

1. Run it on the machine the entry would serve. The reference machine is rafaminu-pc (Standard tier, AI Score 23). Before starting there: stop the REAL8 runit services (`real8-arb-bot`, `real8-arb-status`, `real8-arb-sync`) for the session, agreed with Rafael, and stay clear of the 21:30 backup window, because a 4.8 GiB file on an 8 GB box can swap and the machine executes trades.
2. `python3 tools/moe-bench.py --report ~/moe-report.md` downloads the candidates and the comparison models (qwen3-1.7b and smollm3-3b from the catalog), verifies every SHA-256, runs llama-bench and, for the hybrid models, a two-turn chat that shows whether the second turn reuses the prompt cache. It prints how long to expect (long) and writes a Markdown table.
3. The entry gate: generation speed at least the reference model's (qwen3-1.7b) on that box AND, for a hybrid, the prompt cache reused on turn 2. A hybrid that re-reads the whole conversation every turn stays out until a llama.cpp bump with upstream PR 28302 (2026-09-08), which is a rebuild, ISA check and signing of three packages.
4. Only a candidate that clears the gate gets a catalog entry, and that entry lands together with two new optional fields: `active_params_b` (feeds the speed estimate) and `class_b` (the dense-equivalent quality class, feeds the ranking that `params_b` does today). Never before, a key nothing reads is the `gpu_offload` mistake again. The LFM license (not OSI, commercial use capped at 10 million USD annual revenue) is acceptable in the catalog, Rafael's decision of 2026-09-15.

An avx2-class data point is worth adding (the beneficiaries are avx2 machines; the reference laptop runs the noavx build): run the tool on any AVX2 machine with `--runtime-dir` pointing at the avx2 runtime and set the field to the more conservative calibration.
