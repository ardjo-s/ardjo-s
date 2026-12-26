# Curated star categories

`docs/stars/catalog.json` is the classification source of truth. It stores one primary category per reviewed repository, including historical assignments for removed stars. The original Sol review is dated 2026-10-31. Later reviews keep their own evidence and provenance. Current counts belong in the generated pages.

The profile README lists all categories in a compact table linking to each category page (`docs/stars/<slug>.md`). Agents can search `docs/stars/stars.json` directly (one compact JSON line per repo, including `purpose` and `keywords`) or run `python3 scripts/search-stars.py "<query>"`. Native GitHub lists use the same category definitions and public memberships after synchronization.

See the [catalog schema](../docs/stars/schema.md) for field definitions and [AGENTS.md](../AGENTS.md) for edit rules.

## Refresh the public export

```sh
python3 scripts/sync-github-stars.py --output-dir docs/stars
python3 scripts/sync-github-stars.py --output-dir docs/stars --check
```

The live refresh requires the owner's `GH_TOKEN` or `GITHUB_TOKEN`. The workflow exposes `GH_STARS_TOKEN` as `GH_TOKEN`. It reads current public stars and metadata, then renders the category pages, `stars.json`, and the marked README section. It does not change native lists. The introduction, social links, and Tokscale block stay outside the generated stars section.

Matching uses stable GitHub node IDs, so renames and transfers retain their category. Live refresh also updates catalog names, URLs, descriptions, archived status, and fork status. If current names would collide with catalog history, it keeps the last valid catalog names and URLs while the export still uses the live names. It preserves the original changed values in `metadata_refresh.previous` and does not change classification evidence. Removed stars disappear from the export. Their catalog records remain for a future re-star. Private repositories are excluded. Archived repositories remain visible, marked as archived, while the owner still stars them.

Unknown stars enter **Unsorted / to classify**. An empty inventory fails without replacing the export. Duplicate pagination entries trigger one re-fetch and are deduplicated by node ID.

`--check` verifies the generated pages against the committed `stars.json` membership and catalog. It detects duplicate entries, inconsistent counts, stale generated files, and broken category links. It does not fetch current GitHub membership. Run the live refresh before claiming the export is current.

The sync workflow runs on `ubuntu-latest`. Its schedule is a daily safety net. Kody's `profile-stars` job dispatches extra syncs when needed. GitHub can delay schedules. An unchanged export produces no commit. The sync concurrency group serializes writes from sync runs on `main`. If another workflow moves `main` during the export, the job rebases and retries the push.

Use `--offline` only to preview the full catalog without GitHub access. It includes historical records and stored catalog metadata, so its output is not a current public-star inventory.

## Classify new repositories

The classifier uses classified neighbours and domain rules. Rules match repository names, descriptions, or topics, not unrelated README text. Low-confidence catalog rows are excluded from nearest-neighbour scoring so they do not poison later picks. Domain-specific skills follow their domain. Generic agent skill packs belong to Agent Methods, Skills & Configuration. Curated `awesome-*` lists follow their subject. Human labels receive extra weight and are not overwritten automatically.

1. Round 1 scores the name and description. Below-threshold picks can use Jev when `TYPESAFE_API_KEY` is configured. High-confidence `mobile-sim` and `generic-agent-skills` rule picks get one Jev noul before they stay high.
2. Round 2 adds available README text, topics, language, and homepage. The classifier runs again before optional Jev enrichment.
3. Round 3 supplies category definitions and available human examples to Jev. Acceptance requires three agreeing votes at or above the duel threshold.

The loop stops when a gate accepts a pick. If the available rounds are exhausted, it publishes a valid stored Jev choice when available, otherwise the classifier's choice. The row retains `review_required`, `classification_confidence: low`, and its last enrichment stage. Missing Jev credentials do not prevent deterministic classification. Identical successful Jev requests can reuse the local cache; failed responses are not stored. The workflow restores a rolling cache before classification.

The classifier workflow runs on `ubuntu-latest` after a successful main sync, a `main` push of `docs/stars/catalog.json` that is not a classify squash-merge, or manual dispatch. With pending rows, it refreshes the catalog and export. A file diff opens or updates the rolling `auto/classify-stars` PR. The workflow verifies its branch, allowed paths, exact head SHA, tests, and export before squash-merging it. Native list synchronization runs in that same job after a classification merge, after a human catalog.json push, or when `workflow_dispatch` sets `force_native_sync`. Classify squash-merges do not start a second job. Idle `workflow_run` jobs with nothing unsorted skip native list sync, Python setup, and the Jev cache restore.

A live repository with a new node ID but an already catalogued name stays in Unsorted for human resolution. Such conflicts are reported in the PR and can remain after a merge. Native list synchronization refuses incomplete classification instead of publishing a guessed membership.

For a network-free preview using fixture features:

```sh
env -u TYPESAFE_API_KEY python3 scripts/classify-github-stars.py --output-dir docs/stars --offline --features-json scripts/testdata/pr14_classify_fixtures.json --no-cache
```

The classifier needs `--apply` to write the catalog and export. `--offline` alone disables GitHub access, not Jev requests.

For a manual correction, read the public repository evidence, choose an existing category, record the reason and provenance, and retain uncertainty when evidence is weak. Preserve prior evidence when replacing a reviewed assignment. Refresh the live export and run the tests. A `main` push of `docs/stars/catalog.json` reconcilies native lists. You can also dispatch the classifier with `force_native_sync`. Do not edit generated Markdown or `stars.json` by hand.

## Synchronize native GitHub lists

Authenticate `gh` as the catalog owner. Reading private memberships requires the owner's `repo` access. Writing native lists requires the classic `user` scope. You can provide a separate `GH_LISTS_TOKEN` with only `user` scope for mutations; the command verifies that both credentials belong to the same catalog owner. The workflow uses `GH_STARS_TOKEN` for reads and `GH_LISTS_TOKEN` for list mutations. Without `GH_LISTS_TOKEN`, the authenticated `gh` credential must have both scopes. The repository-scoped `GITHUB_TOKEN` is not a replacement for the owner's credentials.

```sh
# Read-only check, exits nonzero when differences remain.
python3 scripts/sync-native-star-lists.py
# Apply differences and read GitHub again to verify convergence.
python3 scripts/sync-native-star-lists.py --apply
```

The command combines the catalog's classifications with current public stars. It checks the authenticated owner and refuses empty or incompletely classified public inventories. Each managed list uses a category's name, description, and slug. It creates missing lists, updates managed lists, and assigns each public star to its category. It removes public entries that are no longer starred from managed lists. It never stars or unstars a repository, deletes a list, or intentionally changes private-repository memberships. Before each write batch it re-reads unrelated list memberships and preserves that latest state. Avoid editing lists or running another synchronizer concurrently: GitHub replaces the full membership set and offers no atomic compare-and-update, so an edit between the last read and write can still race.

The initial migration uses `--adopt-legacy` to rename the old lists while keeping their IDs and private memberships. Ordinary runs omit that flag. A partial failure is safe to retry after a read-only check. A successful second run reports zero list edits and zero membership updates. If stars change during verification, the script recalculates the plan once from fresh inventories. A second change fails the run.

The classifier workflow adds `--defer-recent` to `--apply`. If every unknown public star is less than 45 minutes old according to GitHub's `starred_at`, the script warns and leaves reconciliation to the next scheduled export and classification cycle. The deadline follows each star across runs. An older unknown star or an empty inventory fails the job. Manual checks and ordinary applies remain strict.
