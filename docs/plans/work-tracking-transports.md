# Work-tracking forges, transports and delivery

## Scope

This ports the earlier work-tracking branch onto the domain contexts. The feature now lives in
`ticketing/` for reads and `forge/` for recognition and delivery; it does not reintroduce a separate
tracking package.

- GitHub and Forgejo ticket reads over REST or the forge's command line, selected by
  `[work_tracking]`.
- Forge recognition from a remote, with a reported plain-Git fallback.
- Agent delivery through `forgetful-factory forge`: issues, comments, pull requests, pinned reviews
  and expected-head merges, dry-run by default.
- Scripted first setup: flags for the model, install consent, project creation and Definition of
  Done; the Python 3.12 preflight fix.
- Forgejo cleanup evidence (`/pulls/N`) through the refactored `Forge` port.

## What the context refactor made redundant

Dropped rather than re-asserted:

- `WorkSource`, `Issue`, `WorkTrackingService` and `adapters/tracking`: replaced by `TicketSource`,
  `Ticket` with a text key, the `Ticketing` port and `ticketing/services/tracking.py`.
- `WorkSourceResolver`: replaced by `Forge.repository(remote)` and `RepositoryRef`.
- The hardcoded `github:` plan prefix and cleanup-marker regex: replaced by
  `TicketSource.id_prefix` and `Forge.is_change_request`.
- The old packaging commit: the branch now starts at the rebased packaging head (`321a365`, pull
  request #1), so that work is not duplicated here.
- Guidance-text tests removed by the refactor are not restored.

## Decisions

**The refactor's contexts are the seam.** `TicketingRouter` dispatches by provider; `ForgeRouter`
tries the configured forges and falls back to plain Git. A plain-Git source is reported, has no
labels, and is not polled. `TrackingService` implements `Ticketing` once over a `TrackerBackend` for
the API and Forgejo transports; the GitHub CLI adapter stays as the incumbent.

**Transport is configuration, not a code path.** `[work_tracking]` stores one transport per forge
and `writes`. Defaults are GitHub `cli`, Forgejo `api`, and `dry-run`. The default config writes no
table, so existing saved data is unchanged. Forgejo needs `FORGEJO_URL`; its API transport needs
`FORGEJO_TOKEN`. A non-GitHub remote with no `FORGEJO_URL` is reported as plain Git and
names the variable; it is never guessed.

**Delivery is dry-run by default.** `forgetful-factory forge` prints JSON. A write happens only when
`writes = "apply"` is saved and the caller passes `--apply`; one without the other is a refusal. A
dry run makes no readiness probe and no request. Merge requires the full expected head: GitHub uses
REST `sha` or `--match-head-commit`, Forgejo uses `head_commit_id`.

**Strictness stays per forge.** GitHub keeps fail-closed validation. Forgejo identity fields fail
the read; optional enrichment is coerced and reported once. Delivery validates the fields it uses
and reports malformed responses instead of repairing them.

## Transport coverage

| Operation | GitHub API | GitHub CLI | Forgejo API | Forgejo CLI |
| --- | --- | --- | --- | --- |
| Read issue and comments | yes | `gh issue view` | yes | refused |
| Create/update issue | yes | `gh issue edit` | yes | fields, labels, milestone, close |
| Reopen issue | yes | `gh issue reopen` | yes | refused |
| Comment create/edit | yes | `gh issue comment`, `gh api` | yes | create; edit by index |
| Create/read pull request | yes | `gh pr create`/`view` | yes | create only |
| Submit/list reviews | yes | `gh api` | yes | refused |
| Merge with expected head | `sha` | `--match-head-commit` | `head_commit_id` | refused |

The four refusals are `forgejo-cli` 0.7.0 limits: it has no reopen, no machine-readable view, no
review submission, and no expected-head merge. Each names the API transport. The CLI never falls
back to REST.

## Verification

The full suite runs through the Nix `checks.tests` target. Delivery and ticketing tests use
recorded HTTP responses and stub `gh`/`fj` binaries; `tests/test_noninteractive_setup.py` runs
public `init` with `stdin=DEVNULL` and flags only. No test contacts a live forge or uses a live
credential. The branch's count and exact tree are recorded in the change report; the sandbox is the
authority.

## Gaps

- Forgejo CLI-only cannot complete review or merge; use the API transport.
- Issue label and assignee updates are read-modify-write, not compare-and-swap.
- CI status is not in the delivery interface; role guidance still reads forge-native CI.
- Pull-request update/close, draft changes after creation and review dismissal are not implemented.
- Multiple Forgejo instances, subpath-served instances and GitHub Enterprise over `gh` remain out.
- The generated Mycelium map was not regenerated.
