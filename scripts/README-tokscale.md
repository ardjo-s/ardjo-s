# Tokscale profile embed

## Usage collection

An owner-managed collector submits available usage from the configured machines every six hours. Its deployment, credentials, coverage diagnostics, and receipts belong in the private operations runbook. Do not start a second collector for the same sources.

The tracked launchd installer, plist, and shell collector are legacy setup files. The plist contains an old checkout path. They do not describe the active scheduler and should not be installed as the current setup. The old Codex automation is not the active collector either.

A successful submission confirms delivery of the available records. It does not prove complete coverage of every provider, account, or API key. The collector's coverage report records those limits separately.

## Public images

The README uses a protected `<picture>` block with tracked assets:

- Light mode uses `assets/tokscale/light.svg`.
- Dark mode uses `assets/tokscale/dark.svg`.

`.github/workflows/tokscale-embed-refresh.yml` requests an hourly run at minute 23 and supports manual dispatch. The owner collector can request a refresh after submission. GitHub can delay schedules.

The workflow runs on Celesto Micro. It downloads both cards with timeouts and retries, validates both SVGs, and commits changed images on `main`. A failed download or validation fails the job and preserves the previous published images. The workflow updates the assets, not the README URLs. Publication uses `GITHUB_TOKEN`.

Upstream caching and collection frequency affect freshness. The embed is not evidence that every usage source has been collected. Avoid copying dated totals or streak values into this guide.

## Refresh and verify

```sh
gh workflow run tokscale-embed-refresh.yml --repo ardjo-s/ardjo-s --ref main
python3 -m unittest discover -s scripts -p 'test_tokscale_embed.py'
```

Manual dispatch refreshes public images only. It does not collect usage from a machine.
