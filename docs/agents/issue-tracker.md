# GitHub Issues

Use `gh` from this repository. Verify the target with
`gh repo view --json nameWithOwner` before publishing. The project tracker is
`yash-kalathiya/fetch-hack`. Jira ticket keys in the budgeting demo are simulated.

- Publish issues with `gh issue create --title "..." --body-file <path>`.
- Read tickets with `gh issue view <number> --json number,title,body,labels,comments`.
- List tickets with `gh issue list` and the relevant `--state` and `--label` filters.
- Use `gh issue create --parent <parent>` or `gh issue edit <parent> --add-sub-issue <child>`
  for native sub-issues. If unavailable, put `Part of #<parent>` at the top of the child body.
- Use `gh issue edit <child> --add-blocked-by <blocker>` for native dependencies.
  If unavailable, put `Blocked by: #<n>` at the top of the child body. A ticket
  is unblocked when all blockers have closed.
- Apply or remove labels with `gh issue edit --add-label` or `--remove-label`.
- Comment with `gh issue comment <number> --body-file <path>`. Post the
  resolution before running `gh issue close <number>`.

**PRs as a request surface: no.**

For Wayfinder, publish the map with the `wayfinder:map` label. Link each child
ticket to the map and apply the matching `wayfinder:research`,
`wayfinder:prototype`, `wayfinder:grilling`, or `wayfinder:task` label.
Look for unassigned, open children whose blockers have closed. Assign the
selected issue when claiming it. After resolving it, link the resolution
from the map.
