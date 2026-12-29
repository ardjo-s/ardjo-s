# AGENTS.md

GitHub profile README for [ardjo-s](https://github.com/ardjo-s). This repository is the public homepage: social links, a Tokscale usage embed, and a curated catalog of public starred repositories.

## Layout

| Path | Role |
|------|------|
| `README.md` | Profile. Hand-edit only outside generated markers. |
| `docs/stars/catalog.json` | Source of truth for star classification. |
| `docs/stars/schema.md` | Catalog field reference. |
| `docs/stars/stars.json` | Generated compact agent index (one JSON object per line, with `purpose` and `keywords`). |
| `docs/stars/*.md` | Generated category pages (except `schema.md`). |
| `scripts/search-stars.py` | Fast zero-dependency FR/EN lookup CLI over `docs/stars/stars.json`. |
| `scripts/sync-github-stars.py` | Live export or offline catalog preview. |
| `scripts/sync-native-star-lists.py` | Check or reconcile native GitHub lists from the catalog and live public stars. |
| `scripts/classify-github-stars.py` | Assign unsorted live stars to existing catalog categories. |
| `scripts/README-stars.md` | Human maintainer notes for stars. |
| `assets/tokscale/` | Generated Tokscale SVGs. Do not hand-edit. |
| `scripts/refresh-tokscale-embed.py` | Renders and validates both linear SVGs. |
| `scripts/README-tokscale.md` | Tokscale maintainer notes. |
| `llms.txt` | Index of files agents should read first. |

## Stars sync

`docs/stars/catalog.json` stores one category per classified repository, matched by GitHub node ID. The live export uses current public stars and metadata. Removed stars remain only in catalog history. Unknown stars enter Unsorted until classified; name collisions can require human resolution.

The sync workflow requests a daily safety-net run on `ubuntu-latest`. Kody's `profile-stars` job dispatches extra syncs when needed. Scheduling delays are possible. The classifier workflow validates and merges its guarded rolling PR when needed, then reconciles native lists after a classification merge or when `force_native_sync` is set. See [the maintainer guide](scripts/README-stars.md) for the full procedure and exceptions.

```sh
# Fast agentic lookup over the current public star index
python3 scripts/search-stars.py "<query>" --json

# Offline preview: includes historical catalog entries (no network)
python3 scripts/sync-github-stars.py --output-dir docs/stars --offline

# Live: requires GH_TOKEN or GITHUB_TOKEN belonging to ardjo-s
python3 scripts/sync-github-stars.py --output-dir docs/stars

# Fail on orphans, duplicates, count mismatches or stale generated files
python3 scripts/sync-github-stars.py --output-dir docs/stars --check

# Preview classification without GitHub, Jev, or cache writes
env -u TYPESAFE_API_KEY python3 scripts/classify-github-stars.py --output-dir docs/stars --offline --features-json scripts/testdata/pr14_classify_fixtures.json --no-cache

# Check native lists without changing them
python3 scripts/sync-native-star-lists.py

python3 -m unittest discover -s scripts -p 'test_*.py'
```

Never edit the README between `<!-- starred-repos-start -->` and `<!-- starred-repos-end -->`, nor any `docs/stars` file that contains `<!-- generated: sol-star-catalog -->`. Change `catalog.json` (and tests if counts change), then run the script.

## Unsorted classification loop

Follow [the classification procedure](scripts/README-stars.md#classify-new-repositories). Keep human labels and evidence intact. Uncertain picks remain marked for review. A name reused by another repository node ID stays Unsorted until resolved.

Only `.github/workflows/classify-github-stars.yml` may squash-merge the rolling `auto/classify-stars` PR after checking its branch, paths, head SHA, tests, and export. The workflow never enables GitHub auto-merge. Owner-authenticated native list synchronization runs after that merge, after a `main` push of `docs/stars/catalog.json` that is not a classify squash-merge, or on `workflow_dispatch` with `force_native_sync`. It preserves private memberships and never changes stars.

If PR creation uses `GITHUB_TOKEN`, the repository must allow GitHub Actions to create pull requests. `GH_STARS_TOKEN` needs repository write permissions for the rolling PR. A separate owner credential, `GH_LISTS_TOKEN` with the `user` scope, can authorize native list mutations. Do not change Tokscale secrets or branch protection.

## Tokscale

Do not edit `assets/tokscale/light.svg` or `assets/tokscale/dark.svg`. Do not change Tokscale workflow secrets, the embed markers in `README.md`, or branch protection. Local submit and twice-daily image refresh are documented in `scripts/README-tokscale.md`.

```sh
python3 -m unittest discover -s scripts -p 'test_tokscale_embed.py'
```

## Rules

- Do not use Devin for star-maintenance automation or its reviews.

- Never print, commit, or rotate repository secrets (`GH_STARS_TOKEN`, `TYPESAFE_API_KEY`, Tokscale tokens).
- Never merge pull requests unless a human explicitly asks. The only exception is `.github/workflows/classify-github-stars.yml`, which squash-merges the rolling `auto/classify-stars` PR after its guards pass. No other PR is auto-merged.
- Keep one primary category per repository. Domain-specific skills follow their domain (video → Image/Video, Unreal → Games & 3D, security audits → Security). Generic agent skills packs not tied to a specific domain go to Agent Methods, Skills & Configuration.
- Preserve original Sol classifications and evidence (`classification_source` absent). Later authorized reviews retain changed fields in `classification_review.previous`. Live metadata refresh retains prior values in `metadata_refresh.previous`. New records carry their own evidence date and source run.
- Do not deploy.
