# AGENTS.md

Agent-facing conventions for this repo.

## Issues, PRs and the project board

Ship small, simple changes to `dev` fast and learn from `dev`. Harden what is observed to break, not
what might. The rules below exist to avoid collisions and keep the shared GitHub quota alive; do not
add ceremony beyond them.

All work is tracked on one org board, [Harumi's Dev Project](https://github.com/orgs/harumi-io/projects/4)
(`harumi-io`, project `4`), across every repo. You never write to it: the cards move by themselves (see
"How cards move"), which keeps the GitHub GraphQL quota free. "Me" is the person running the session
(`gh api user --jq .login`).

### What you may do

Without asking:

- create issues in any harumi-io repo for the work you are about to do;
- edit, label, assign, comment on and link issues and PRs that **I authored or am assigned to**.

Ask first before you edit, comment on, label, reassign, re-status or close an issue or PR that
belongs to someone else. Never delete an issue, PR, comment or board item.

**Do not write the board.** No `gh project item-add`, `item-edit`, `item-list` or `field-list`, and
no `set_status`: they are GraphQL, and many agents share one token, so they exhaust its 5,000/hour
quota and everything starts failing with `API rate limit already exceeded`. Only a person moves a
card by hand, in the project UI, to pause an item.

**Do not poll.** Look at a PR, a check or an issue once per step, not in a loop: no `gh pr checks --watch`,
no sleep-and-recheck on `gh pr view`, `gh pr list`, `gh issue view` or `gh issue list` (all GraphQL, so
each repeat spends the shared quota). To wait for CI, read it over REST at most once a minute
(`gh api repos/{owner}/{repo}/commits/<sha>/check-runs --jq '.check_runs[]|"\(.name) \(.conclusion)"'`),
or tell me what is pending and stop.

### Before writing code

Skip this for read-only questions and reviews. Otherwise do one quick REST check for collisions
(REST has its own quota and nothing queries the board), and say in a line what you found:

```bash
gh api -X GET search/issues -f q="<keywords> org:harumi-io" -f per_page=20 \
 --jq '.items[] | "\(.repository_url|sub(".*/";""))#\(.number) [\(.state)]\(if .pull_request then " PR" else "" end) @\((.assignees//[])|map(.login)|join(",")) \(.title[0:70])"'
```

Look at open PRs' files (`gh api "repos/{owner}/{repo}/pulls/<n>/files" --jq '.[].filename'`) only for
one that looks related.

- **Collision:** an open issue assigned to someone else, or an open PR or branch by someone else,
  that touches the same files, endpoint, table or feature. **Stop and ask me** (continue,
  coordinate or pick another task) before writing code. My own work is not a collision.
- **Bot PRs** (Dependabot, `harumi-docs-drift-manager`) are only a heads-up about rebase and merge
  order when they touch the files you change. They are not a reason to stop.
- A **closed** issue that looks like the same problem: tell me, it may be a regression or duplicate.

### Create or use the issue

- Work that needs tracking (a feature, a bug someone reported, anything with more than one PR) gets an
  issue. A small, self-explanatory fix or chore may go straight to a PR with no issue.
- A matching issue that is mine or unassigned: use it. One assigned to someone else is a collision.
- No match: create one without asking, in the repo where the code lands, with the right type:
  `gh issue create --type <Feature|Bug|Task|Chore> --title "Area: short description" --assignee @me --body "..."`.
  A few lines saying what and why is enough; the template is optional. Use labels that already exist
  and never invent one.
- Do not add it to the board or set its Status: `add-to-project.yml` puts a new issue on the board
  at `To Do`, and the rest follows from its PR.
- GraphQL exhausted (`gh api rate_limit --jq .resources.graphql`)? `gh issue create` and
  `gh pr create` fail, but REST works: `gh api -X POST repos/{owner}/{repo}/issues -f title=... -f type=Task`
  and `gh api -X POST repos/{owner}/{repo}/pulls -F draft=true ...`. Labels over REST:
  `gh api -X POST repos/{owner}/{repo}/issues/<n>/labels -f 'labels[]=ready-when-green'`.
  `gh pr ready` has no REST form: wait for the reset instead of retrying in a loop.

### How cards move

Nobody sets Status, agents included. The board does, from the PR:

| Status | Means | Moved there by |
| --- | --- | --- |
| `To Do` | Not started, or paused or dropped. | `add-to-project.yml` when the issue is opened. |
| `In progress` | A PR that closes the issue exists and is a draft, or the issue was reopened. | The board's `Pull request linked to issue` and `Item reopened`; `pr-status.yml` when a PR goes back to draft. |
| `In review` | The PR that closes the issue is out of draft. | `pr-status.yml`, when the PR is marked ready. |
| `Done` | Merged, or the issue closed. | The board's `Pull request merged` and `Item closed`. |

`Refs #N` does **not** link the issue, so a PR that only `Refs` it leaves the card alone. Use it for
partial work. Never edit a card to "fix" it; if it looks wrong, say so to me.

### Pull requests

- Open the PR as a **draft** early, with `Closes #N` (or `Closes harumi-io/<repo>#N` across repos;
  `Refs #N` for partial work) when there is an issue. Push to it while it is a draft: the review bot
  skips drafts.
- When the work is complete and you have read your own diff, add the `ready-when-green` label on the
  final push. The `undraft` job (the last job of CI) then marks the PR ready once CI is green, which
  starts the review bot and moves the issue to In review. Without the label a draft stays a draft:
  do not add it earlier. After the job finishes, check the PR is no longer a draft; if it still is
  (job failed, expired token), run `gh pr ready <n>` yourself.
- To go back to draft to keep working, remove the label first
  (`gh api -X DELETE repos/{owner}/{repo}/issues/<n>/labels/ready-when-green`) and add it again on the
  new final push.
- **Size:** one responsibility per PR, however many lines that takes. UI changes get a screenshot.
- Do not force-push after review starts.
- **PR body:** `What`, `Why`, `Testing`, and the issue link. Add `Risk` only for auth, billing, data,
  deploy or infra changes. A few lines each is enough.
- Say what you did, one line per action ("Created harumi-api#512", "Opened draft PR #513"). Scope
  changed mid-task? Update the issue so it stays true.

### Naming and format

- **Branch:** `type/short-kebab-slug`.
- **Commit and PR title:** `type(scope): subject`. Types: `feat fix perf refactor docs test ci chore revert`.
  Scope is an optional lowercase area. Present tense, lowercase, no trailing period, 72 characters or
  fewer. The commit body explains why. No `Co-Authored-By` trailers. Exempt: `Promote dev to main`,
  `chore(deploy-dev): …`, bot PRs.
- **Issue:** title `Area: short description`, in English. Set the issue type (`Feature`, `Bug`, `Task`
  or `Chore`) instead of a type label. One problem per issue; name its blockers.
- Never put secrets or customer data in an issue, PR, comment or screenshot.
- The longer standard lives in `harumi-io/.github-private` (`docs/issues-and-prs.md`); it is a
  reference, not a checklist.

### Priority and effort

These are org issue fields set on the issue, not labels and not board columns: `Priority` (Urgent,
High, Medium, Low) and `Effort` (High, Medium, Low). Set them only when I say so; never guess.

```bash
set_issue_field() {  # set_issue_field <repo> <issue-number> <field name> <value>
  local id; id=$(gh api orgs/harumi-io/issue-fields | jq -r --arg n "$3" '.[]|select(.name==$n).id')
  jq -n --argjson id "$id" --arg v "$4" '{issue_field_values:[{field_id:$id,value:$v}]}' \
    | gh api -X POST "repos/harumi-io/$1/issues/$2/issue-field-values" --input -
}
set_issue_field <repo> <issue-number> Priority High
```

### Big tasks: one parent, sub-issues for the pieces

If a task needs more than one PR, or touches more than one repo, file **one parent** (type `Feature`:
the goal and the order of the pieces) and a **sub-issue per piece**, created as you reach them rather
than all up front:

```bash
gh issue create --type Feature --title "Billing: ..." --body-file parent.md
gh issue create --type Task --title "Billing 1: ..." --parent <parent-number-or-url>
gh issue edit <n> --parent <parent-number-or-url>   # attach an existing issue
```

- Number the pieces in order (`Billing 1`, `Billing 2a`). A piece may live in another repo: pass the
  parent's URL. Each piece's PR says `Closes #piece`.
- On the board only the parent shows, with its sub-issue progress bar. The parent has no PR of its own
  and stays **To Do** while the work is under way.
- **The parent closes by itself** when every piece is closed (`close-completed-parent.yml`). Add the
  last piece before you close the second-to-last, or the parent closes at once.
- `harumi-cli` is public, so it carries an inline copy of the shared close-completed-parent workflow instead of calling it. Keep both in sync.
