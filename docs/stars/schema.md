# Star catalog schema

`catalog.json` is the only source of truth for classification. Generated Markdown and `stars.json` are derived from it plus (on a live run) public GitHub star membership and metadata.

Schema version: `1`.

## Root

| Field | Type | Meaning |
|-------|------|---------|
| `schema_version` | number | Must be `1`. |
| `account` | string | GitHub login whose public stars are catalogued (`ardjo-s`). |
| `classification` | string | Label of the baseline Sol review (`Sol final`). |
| `snapshot` | string | Date of that baseline (`2026-10-31`). Later additions keep their own `evidence_read_at`. |
| `categories` | array | Category definitions in canonical family order. The profile README, index, category pages and `stars.json` must use this same order. |
| `repositories` | array | One object per classified public repository. Sorted by `name` case-insensitively in the file. |

## Category

| Field | Type | Meaning |
|-------|------|---------|
| `id` | string | Stable id (`category_01` … `category_26`). `unsorted` is reserved for unclassified live stars and must not appear here. |
| `name` | string | English heading shown on the profile. |
| `slug` | string | File stem for `docs/stars/{slug}.md`. `[a-z0-9]+(-[a-z0-9]+)*`, not `readme`. |
| `emoji` | string | Heading prefix. |
| `family` | string | Group used by the index and README order. |
| `description` | string | One-line English blurb on the profile. |
| `definition` | string | French boundary rules for classifiers. |

## Repository

| Field | Type | Meaning |
|-------|------|---------|
| `id` | string | GitHub repository node id. Matching is by this id, so renames keep the category. |
| `name` | string | Canonical `owner/repo`. |
| `url` | string | Must be `https://github.com/{name}`. |
| `description` | string | Public GitHub description, refreshed from live stars. Earlier values remain in `metadata_refresh.previous`. |
| `category` | string | Exactly one `categories[].id`. |
| `purpose` | string | Usage summary, which can use the description's language. |
| `keywords` | string[] | French and/or English search terms, often including GitHub topics. |
| `review_required` | boolean | Evidence or boundary is uncertain; the repo is still classified. |
| `evidence_quote` | string | Evidence supporting the category. Automatic rows use a normalized README excerpt or description, with a fallback when neither is available. |
| `evidence_status` | string | How the evidence was read (`read`, `readme_read_excerpt`, …). |
| `archived` | boolean | GitHub archived flag from the last live refresh. |
| `fork` | boolean | GitHub fork flag from the last live refresh. |

Optional on later additions:

| Field | Type | Meaning |
|-------|------|---------|
| `evidence_url` | string | Page that was read. |
| `evidence_read_at` | string | ISO date of that read. |
| `evidence_sha256` | string | Digest of retrieved README bytes when recorded. |
| `classification_source` | string | Workflow run, `jev:<date>` when TypeSafe System One accepted a low-confidence row, or other provenance. |
| `classification_confidence` | string | `high` or `low` on automatic rows that went through the enrichment loop. `low` means the gates never accepted a pick and the best available existing category was published anyway. Omitted on original Sol records and on older auto rows classified before the loop existed. |
| `classification_rounds` | number | Last enrichment stage reached (1–3). A fallback records 3 even when Jev voting was unavailable. |
| `review_candidates` | string[] | Optional finalist category ids in classifier order. The published fallback can choose a different finalist without reordering this field. |
| `metadata_refresh` | object | Last metadata refresh date and original changed fields under `previous`. Live refresh updates name, URL, description, archived status, and fork status without changing classifications or evidence. Removed stars retain their historical record. |
| `review_resolution` | object | Recorded boundary decision (category, reviewer, approval). |
| `classification_review` | object | Subsequent evidence review: date, reviewer, selected category, review confidence (`high` or `moderate`), rationale, pinned evidence URL and SHA-256, and the changed fields under `previous` for historical verification. This records agent review without relabelling it as a human decision. |

Original Sol rows omit `classification_source`. Do not change their classification or evidence unless the owner asks. Live metadata updates and authorized reviews retain prior values in the audit fields above.

Auto-classified rows always have `classification_source` and use an existing category. Human labels are not overwritten automatically. See [the classification procedure](../../scripts/README-stars.md#classify-new-repositories) for enrichment, thresholds, fallback behavior, and name-collision handling.

`review_required` records unresolved evidence or a category boundary. It can remain true on a human-labelled record. It is separate from the automatic `classification_confidence` field.

## Generated `stars.json`

Produced by `scripts/sync-github-stars.py`. Not a classification source. Serialized as valid JSON with one compact object per line inside `categories` and `repositories` so agents can `rg` a single repository record on one line or query it with `scripts/search-stars.py`.

```json
{
  "schema_version": 1,
  "account": "ardjo-s",
  "repository_count": 1,
  "categories": [
    {"id":"category_01","name":"AI Coding Agents","slug":"ai-coding-agents","count":1}
  ],
  "repositories": [
    {"id":"R_kgDO...","name":"owner/repo","url":"https://github.com/owner/repo","description":"…","category":"AI Coding Agents","category_id":"category_01","archived":false,"fork":false,"purpose":"…","keywords":["…"]}
  ]
}
```

Repositories are sorted by `name` case-insensitively. `id` is the GitHub node id used for matching. `categories` follows family order, including `unsorted` last when live stars are unclassified. Counts are generated; do not copy live totals into this example. Live membership can be smaller than the catalog when stars were removed.

Optional generated repository fields are `purpose` (usage summary from `catalog.json`), `keywords` (search terms from `catalog.json`), `review_candidate_names` (candidate category names), `classification_confidence` (`high` or `low`), and `classification_rounds` (last enrichment stage reached). `purpose` and `keywords` appear on classified rows when non-empty in `catalog.json`, and are omitted on `unsorted` rows.
