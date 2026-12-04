# Security model: ardjo-s

This document records the repository threat model and publication boundaries. **(user)** marks a fact the owner confirmed; everything else is inferred from the code. Update this file when entry points, account types or assets change.

## Component

Public GitHub profile, star catalog, native star lists, and owner-operated maintenance scripts. There is no application server in this repository. GitHub serves the committed profile and generated artifacts publicly.

## Entry points and who can reach them

- Public README, generated pages, SVG assets, and Git history.
- GitHub Actions schedules, manual dispatches, relevant pull requests, and classifier-triggering main pushes or workflow completions.
- Owner-operated scripts that read GitHub metadata, classify stars, or download public Tokscale cards.
- The owner-authenticated native list synchronizer, which writes list names, descriptions, and public repository memberships through GitHub GraphQL.

## Assets
- Secrets or API keys committed to the repository or its history **(user: committed secrets anywhere are a top asset)**.
- The owner's machines, shell environment, GitHub credentials, star classifications, and private repository memberships.

## Attackers that matter

- Crafted repository metadata or README content consumed during classification.
- A supply-chain or CI attacker working through workflow dependencies or a compromised owner credential.
- A malicious local process that can read credentials or change files used by maintenance scripts.

## Existing controls

- Workflow secrets are never intentionally printed or committed.
- The rolling PR merge checks its branch, allowed paths, exact head SHA, tests, and generated export.
- Public exports filter private stars before rendering. Native list synchronization preserves private-repository memberships and never changes stars.
- Native list writes require the authenticated catalog owner. Empty or incompletely classified public inventories fail before writes.
- Both Tokscale SVGs are validated before publication. Failed downloads preserve the previous published images.

## Out of scope / accepted risk
- None recorded.

## Finding tags
- `Component`, `Repository`, and `CVE` for dependency findings **(user)**.
