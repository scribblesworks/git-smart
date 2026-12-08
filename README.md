# Git Smart

<picture>
  <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.svg">
  <img src="assets/logo.svg" alt="git-smart — Taking the KAOS out of Git." width="680">
</picture>

**Taking the KAOS out of your working tree.**

**AI-assisted staging, committing, and publishing.**

Use `git sa` to stage related files or hunks, `git sc` to write a Conventional
Commit message, and `git sm` to plan and optionally publish commits. Use
`git sr` to review tracked repository content and apply selected repairs. Interactive approval is the default.

## Contents

- **Get started** · [Install](#install) · [Quick start](#quick-start)
- **Review and improve a repository** · [Repository review](#review-a-repository) · [Inspect and apply fixes](#inspect-and-apply-fixes) · [Privacy and history](#local-privacy-and-historical-scope)
- **Stage, commit, and publish** · [Review a staging group](#review-a-staging-group) · [Review a commit message](#review-a-commit-message) · [Plan a batch](#plan-a-batch-with-git-smart) · [Publish after a batch](#publish-after-a-batch)
- **Save and recover work** · [Saved repository reviews](#save-and-resume-a-repository-review) · [Cached analysis and saved reviews](#cached-analysis-and-saved-reviews) · [Recover a saved execution](#recover-a-saved-execution)
- **Configure Git Smart** · [User configuration](#manage-user-configuration) · [Backends](#configure-a-backend) · [Reasoning effort](#reasoning-effort) · [Command reference](#command-reference)
- **Operate and maintain** · [Safety and limitations](#safety-privacy-and-limitations) · [Troubleshooting](#troubleshooting) · [Update or uninstall](#update-or-uninstall) · [Develop and test](#develop-and-test)

## Install

Git Smart requires Git 2.34 or later and Python 3.11 or later. It runs on Linux and WSL. The installer uses the Python standard library and needs no package manager or root access.

```sh
cd ~/git/git-smart
./install.sh
```

The installer links `git-smart-add`, `git-smart-commit`, `git-smart-batch`, and `git-smart-review` into `~/.local/bin`, registers the global aliases `sa`, `sc`, `smart-add`, `smart-commit`, `smart`, `sm`, `smart-review`, and `sr`, and creates the user configuration if it is absent. The links point to this checkout. Keep it at the same location. The installer stops if a destination link or global alias conflicts with an existing one.

On a fresh install, choose a backend and optionally choose Classic output.
The installer selects one detected CLI automatically when it is the only choice.
Without a prompt, the detection order is Codex, Claude Code, then Ollama. If
none is detected, Git Smart installs with Codex selected and setup pending.
Installation checks executables separately from authentication and connectivity.
It makes no inference requests and does not install AI tools. Agent 86 uses
local remarks by default on fresh installs.

```sh
./install.sh --defaults
./install.sh --backend claude
./install.sh --non-interactive --backend ollama --model your-model
./install.sh --non-interactive --backend openai_compatible --endpoint https://gateway.example/v1 --model your-model
git sm doctor
```

Setup options apply to fresh installations. Upgrades preserve existing settings
and skip the setup questions. Select another provider later through
`git sm config`. Keep API keys in the backend's credential environment variable.

The aliases use absolute launcher paths through `$HOME`. To run the launchers directly, add `$HOME/.local/bin` to your shell's `PATH` if necessary.

## Quick start

```sh
git sa
git sc
```

Repeat to commit the next group. You can also use either command independently.

```sh
git add main.tf
git sc

git sa
git commit

git sa modules/appstream/
git sa --dry-run
git sc --dry-run
git sa --yes
git sc --yes
```

To handle a directory separately, exclude it from smart add:

```sh
git sa --exclude path/to/directory
```

Repeat `--exclude` for multiple paths. Paths are literal and relative to the
current directory. Git Smart omits matching staged, unstaged, and untracked
changes from analysis and leaves existing index entries in place. Check the
index before a later commit because previously staged files are still staged
and can be included by `git sc`.

## Review a repository

Use `git sr` on a clean or dirty worktree. By default, it scans current
versions of tracked files, including tracked files that match ignore rules.
Use `--committed` to inspect the tracked tree at HEAD. Remediation is
available only for working-tree review.

```sh
git sr
git sr --privacy --portability
git sr --docs --writing-standard asd-ste100
git sr --docs --missing-only
git sr --public-ready --history
git sr --public-ready --backend disabled
git sr --dry-run --json
git sr --fix
```

General review covers privacy, portability, documentation, and repository
hygiene. Public-release review also checks for a conventional license file
and common distribution issues. Combine focused flags to restrict the
review. Git Smart reports scanned and omitted files. Findings and coverage
do not certify readiness for publication.

With `--docs`, Git Smart asks the configured AI backend to draft missing
README.md and AGENTS.md files using the selected writing standard and
sanitized repository evidence. Add `--missing-only` to focus on new files.
Run explicit privacy, portability, public-release, and history checks separately.
This mode also considers CONTRIBUTING.md, SECURITY.md, and CHANGELOG.md when
tracked evidence supports them. It can propose a missing .gitignore and an
environment example with blank values. It leaves existing files intact and
does not choose a license or create project policies. If AI is disabled or
cannot provide a document, Git Smart can offer an evidence-based starter.

### Inspect and apply fixes

Enter a finding number or choose **Inspect finding** to open its details.
The details show nearby local evidence when available and explain why a
finding needs manual action when there is no patch. Credential-like lines
are masked. Use **[D]** to inspect the diff,
**[A]** to approve the fix, **[E]** to edit its replacement, or **[S]** to
skip it. After editing, review and approve the new patch. From the findings
screen, select **Review and apply approved fixes** and confirm the working
tree write. `--fix` still requires approval. You can inspect the combined
diff before writing.

Use **Select fixes to approve** to list findings with patches. Use
**Manage privacy exceptions** to find references that can be allowed for
an exact occurrence. **Review warnings** keeps the finding numbers from
the main screen. **Reanalyze repository** requests a fresh review.

Git Smart uses the existing colored diff viewer and configured pager. It
validates the original file content, rejects overlapping proposals or
unsafe paths, and verifies the applied file content. The apply operation
does not stage, commit, or publish. Select **Open Git Smart commit planning**
after a successful application to start interactive batch review with
publication disabled.

With sufficient evidence, AI review can propose complete README and
AGENTS.md files and update existing documents or project settings. The
deterministic review can propose evidence-based starter documents,
portable shell home paths, Compose endpoint configuration, and an ignore
file where applicable. These are proposals. Review the actual patch and
run project verification separately. No review runs repository tests,
scripts, or services automatically.

### Local privacy and historical scope

Run `git smart config privacy-profile` to fill unset privacy settings with
your local username, hostname, and home directory. You can also run
`./install.sh --privacy-profile` during installation or an upgrade.
Both commands save the profile in your user configuration and preserve
values you have already set, including empty lists.

Configure identifiers in trusted user configuration. Git Smart compares
them locally and withholds matching file content from the AI request.

```toml
[review.privacy]
usernames = ["example-user"]
hostnames = ["example-workstation"]
paths = ["/home/example-user/"]
ip_addresses = ["192.0.2.10"]
email_addresses = ["user@example.test"]
```

The review also checks common patterns for keys and tokens, sensitive
filenames, personal home paths, contact addresses, internal domains, and
private IPv4 endpoints. Hosts and contact addresses are contextual findings.
Attribution is preserved. The scan can miss sensitive information, including
values outside its profile and heuristics.

Review omits recognizable placeholders and detector syntax from its
findings. These matches still trigger the same rules for withholding
files. With an AI backend enabled, Git Smart can send fixed labels for
an ambiguous example or assertion as part of the normal review request.
It keeps the matched value, surrounding source, and path local.
AI cannot dismiss credential detections. Use `git sr --verbose` to
see counts and reasons for omissions. With `--backend disabled`,
classification uses local rules only.

In a finding, **[X]** saves a repository exception and **[G]** saves a
global exception for the same exact occurrence. Exception fingerprints
include the file, category, line, and value. Inspect or remove them in
`review.privacy.exceptions` with `git sm config`. Exceptions affect findings.
They cannot authorize AI transmission or suppress credential detection.

`--history` scans bounded path/blob pairs in commits reachable from local
refs. It reports commit IDs and paths. It does not fetch history or supply
historical file contents to AI. Shallow clones and scan budgets limit
coverage. Rotate or revoke any exposed credential. Removing files from the
current tree leaves older copies in commits, clones, and forks. The command
does not rewrite history or publish changes.

### Backend and writing preferences

Repository review inherits the configured backend and supports Codex CLI,
Claude Code CLI, Ollama, and OpenAI-compatible endpoints such as LiteLLM.
Use `--backend`, `--model`, or `--effort` to override review preferences.
`disabled` and `none` are equivalent. Disabled review uses local checks and
deterministic fixes, with no backend initialization or inference. Other
commands that need AI to produce a new plan or message explain this limit.
A dry run can use the selected backend.

```sh
git sm config set review.backend disabled
git sm config set review.documentation.writing_standard asd-ste100
git sm config set review.documentation.writing_standard project
git sm config reset review.documentation.writing_standard
```

The default writing preference uses [ASD-STE100 principles](https://www.asd-ste100.org/about_STE.html).
Select `plain` for plain technical English or `project` to preserve the
current project style. Use `--no-writing-review` to omit style-only findings.
Git Smart does not perform formal ASD-STE100 compliance validation. Set
`review.documentation.instructions_file` to a trusted absolute local file
for optional writing guidance. Git Smart checks that file before supplying
it with sanitized project evidence. Files with detected private content,
large files, and unsupported content stay out of the request.

### Save and resume a repository review

Choose **[V] Save and exit** to keep findings, proposals, skips, and
approvals in the worktree's private Git metadata. Use `git sr --session-status`
to validate the saved review, `git sr --resume` to open it, or
`git sr --clear-session` to remove it. Saved scope and writing preferences
are reused. Resume works with `--backend disabled` and makes no new AI
request. If target content changes, start a fresh review. An interrupted
application checkpoint records the proposed result so you can verify which
files changed. Uncertain remaining fixes require fresh review.

Configure review limits, profiles, privacy identifiers, and writing
preferences under **Repository review** in `git sm config`. See
[config.example.toml](config.example.toml).

[Repository review terminal walkthrough](docs/repository-review-capture.txt) · [ANSI capture](docs/repository-review-capture.ansi)

### Review a staging group

Smart add collects staged changes, unstaged tracked patches, and untracked files that Git does not ignore. With staged changes present, it asks the model to find complementary work. Starting paths are relative to the current directory. They guide the analysis and can lead to recommendations outside those paths.

In this example, `auth.py` contains two independent edits. Git Smart recommends staging only the session change.

```text
Proposed staging groups
2 logical change groups

[1] Add session retention (recommended)
    auth.py (1 of 2 hunks)
    Keep the session available after token refresh.

────────────────────────────────────────────────────────────

[2] Adjust diagnostics

Enter a group number to stage it after confirmation.

Available actions

  [D]  Inspect diff
  [H]  Select hunks
  [R]  Reanalyze changes
  [Q]  Cancel

Selection [Q]:
```

Enter `1` to open the confirmation screen.

```text
Selected units
  auth.py (hunk)

Stage these units? [y/N]:
```

Enter `y` to stage the hunk. Git Smart reports the result in the normal terminal buffer.

```text
Staged 1 unit. 0 full files, 1 partial hunk.
```

Use `D` from the group screen to preview the current selection before staging.
Use `H` to refine that selection. In the hunk screen, enter a number to toggle
a unit or `D number` to inspect it. Press Enter there to apply your selection
and open the staging confirmation. At the main group screen, Enter cancels.
Use `R` to analyze the current changes again.

Git Smart uses zero-context Git hunks to separate edits that have unchanged lines between them. Adjacent or overlapping edits can form one hunk. If the model flags a mixed hunk, you can select the whole hunk, leave it unstaged, or cancel and use `git add -p` for manual review. Git Smart handles binary changes, deletions, mode changes, symlinks, and untracked files as whole-file units. A rename can appear as a deletion and an addition. Review both sides before staging.

### Review a commit message

Run `git sc` to review a message based on the staged patch and up to 12 recent commit subjects. In this example, the diagnostics hunk is still unstaged. Use `E` to edit in the configured Git editor, `R` to regenerate with optional guidance, and `D` to review the staged diff.

```text
Proposed commit message

fix(auth): preserve sessions during refresh

Keep the session available while the token refreshes.

Available actions

  [Y]  Commit
  [E]  Edit commit message
  [R]  Regenerate message
  [D]  Inspect diff
  [Q]  Cancel

Selection [Q]:
```

Enter `y` to commit, or press Enter to cancel. When warnings are present, the menu offers `C` to continue explicitly. A failed Git state check requires a new analysis.

The command uses native Git commit behavior for authorship, hooks, and signing. The generated message supplies the commit text, so Git's template is skipped. `--amend` compares the index with the previous commit's parent and warns if a local remote-tracking ref contains HEAD. Remote-tracking refs reflect the last fetch. Git Smart does not contact Git remotes.

## Plan a batch with Git Smart

```sh
git sa
git sc
git sm --dry-run
git sm
git sm --auto --max-commits 3
git sm --auto
git sm --auto --exclude litellm/
```

Git Smart uses one planning request for the eligible changes and provisional
commit messages. The plan lists dependencies, files, and staging units. In
the approval menu, enter a group number to inspect its files, hunks, or
warnings. Use `I` for individual approval, `S` to select and reorder groups,
or `A` to execute the currently eligible selection. Prerequisites keep their
original display numbers when the execution order changes. Use `W` to review
warnings, `D` to inspect a diff, `E` to edit a message, `R` to reanalyze, or
`Q` to cancel. Enter also cancels at the main prompt.

Large groups show selected directory counts or a shortened list.
Group inspection and `--verbose` show the full list. Set
`ui.file_list_limit` with `git sm config set ui.file_list_limit 8` or
override it with `--file-list-limit 8`. A rename can appear as a deletion
and an addition because the planner works from Git's staging units.

[Commit plan and warning review terminal captures](docs/group-layout-capture.txt) · [ANSI capture](docs/group-layout-capture.ansi)

Reproduce the fixture in any terminal with `python3 tests/terminal_demo.py`.
It needs no Git repository or AI request.

In automatic mode, Git Smart skips review-required groups and their dependents.
`--auto` skips Git Smart's approval prompts. Git signing, SSH authentication,
credential helpers, and hooks can still prompt. Git Smart pauses activity and
title updates during commit and publication so those tools can use the terminal.
When a runner has no controlling terminal, configure its normal Git
authentication and signing before running automatic mode. A failed commit
leaves the staged changes available for review and prevents publication.
An existing staged diff can belong to the first commit only. If the batch
cannot commit that staged diff, it leaves the index alone and skips work that
could mix with it. If an excluded path is already staged, the batch stops for
manual index review.

### Screen navigation

Interactive review uses an alternate terminal buffer when both input and output
are terminals and the terminal type supports it. The normal shell buffer stays
in place. Use the mouse wheel to scroll. Press ↑ or ↓ to move one
line at a time. Page Up and Page Down move by approximately a viewport. Home
and End jump to the start and end. The actions and prompt remain available
while you scroll. Short terminals show shortcut keys and let you press `?`
to inspect their labels. The view reflows after a resize.

Back restores the immediate parent's scroll position and current choices.
Git Smart suspends screen rendering and mouse tracking while the configured
Git pager or editor is open. If the pager is `cat` or unavailable, the diff
opens in the application viewport.
Navigation makes no AI requests. Once execution starts, progress and results
remain in the normal terminal buffer.

The screen mode uses the xterm-compatible alternate buffer available in many
Linux terminals, Windows Terminal through WSL, and compatible SSH and tmux
sessions. Unsupported terminals, `TERM=dumb`, redirected streams, and JSON
use plain output. Use `--navigation-style append` for a traditional transcript
or set `ui.navigation_style` with `git sm config set ui.navigation_style append`.

[Captured scrolling walkthrough](docs/scrolling-capture.txt) · [ANSI capture](docs/scrolling-capture.ansi)

Run `python3 tests/navigation_demo.py` for a fixture with no AI calls or Git
operations. Select group 8, inspect its warnings and diff, approve it, and
return to the plan to see the eligibility count change.

### Diff appearance

The built-in viewer uses Git's unified diff layout and colors by default.
File and hunk headers identify the patch. In word mode, the viewer adds
emphasis to changed spans while retaining separate removed and added lines.
Plain mode keeps the same diff markers without color.

In a built-in diff view, enter `W` to toggle word highlighting, `C` to toggle
color, or `B` to return. Changes apply to this invocation. The viewer
keeps its scroll position when the display mode changes. Smart add and batch
group diffs show the selected units. Smart commit shows the staged patch.
For a complete working-tree diff of a file, use `git diff -- path/to/file`.

| Persistent key | Values | Default |
| --- | --- | --- |
| `ui.diff.style` | `standard`, `word` | `standard` |
| `ui.diff.color` | `auto`, `always`, `never` | `auto` |
| `ui.diff.renderer` | `auto`, `builtin`, `external` | `auto` |

```sh
git sm --word-diff
git sa --no-word-diff
git sc --no-color
git sm --color --diff-renderer builtin
git sm config set ui.diff.style word
git sm config get ui.diff.style
git sm config reset ui.diff.style
```

Use `--diff-style`, `--diff-color`, and `--diff-renderer` on any review
command. Their environment variables are `GIT_SMART_DIFF_STYLE`,
`GIT_SMART_DIFF_COLOR`, and `GIT_SMART_DIFF_RENDERER`. Command-line flags
take precedence over environment variables and saved settings. `NO_COLOR`,
redirected output, and unsupported terminals suppress built-in ANSI styling.
With `auto` color, the viewer honors Git's diff color setting and its old,
new, file header, and hunk colors.

With `auto` or `external` renderer selection, Git Smart uses an explicit
`GIT_PAGER`, global `core.pager`, or `PAGER` when available. Otherwise it
uses the built-in viewer. Select `builtin` to keep Git Smart's scroll and
style controls. If a pager is configured, `P` opens it from that viewer.
Use `GIT_PAGER='less -R'` for native paging, or `GIT_PAGER=delta` if Delta
is installed and you want its own rendering and controls. Repository-local
pager and external-diff commands are ignored. These options change the
display only and leave the staging patch and AI request unchanged.

[Actual terminal captures](docs/diff-review-capture.txt) · [ANSI capture](docs/diff-review-capture.ansi)

### Warnings

| Terminal label | Batch behavior |
| --- | --- |
| Info | Gives context. |
| Advisory | Explains a concern and permits execution. |
| Review required | The group stays unstaged unless explicitly approved. |
| Blocked | Fix the underlying issue before execution. |

Behavioral risks and operational concerns are advisory by default. A real
prerequisite affects execution order. Speculative relationships are
informational by default. Ambiguous groups, partial staging limitations, and
possible runtime files require review. Change these semantic defaults under
`[smart.warnings]`, for example:

```sh
git sm config set smart.warnings.behavioral_risk review_required
git sm config set smart.warnings.generated_files advisory
```

The supported values are `info`, `advisory`, and `review_required`.
JSON retains stable warning codes and severity values. Configuring a semantic
warning does not change the rules for sensitive content, repository state,
patch validation, or publication.

The plan distinguishes sensitive filename matches from possible credential
patterns. Batch planning can include `.env.example` files when their changes
pass local credential checks and do not match a configured sensitive path
pattern. Leave credentials blank in templates. Withheld paths are omitted
from the AI request. In a fresh interactive plan, choose **[H] Review
withheld paths** to inspect a path and add it as a separate local commit
group. Adding a withheld path disables saving and publishing that plan.
Committing sensitive files can retain their contents in Git history.
Use `--allow-sensitive` only if you intend to send the affected context to
the backend.

Warning review counts groups with an approval and groups still awaiting review.
An approved warning still shows its explanation, recommended action, and affected
paths. Its label is marked as acknowledged and the group number turns green in
color terminals when the group is explicitly approved. Use **Acknowledge warnings
only** in warning details to record review. Acknowledgment can make an already
selected group eligible without changing the selection.
Skipped groups stay visible with a **Skipped by user** badge. Their warnings remain
visible, and dependent groups show why they are deferred. Skipping clears approval.
Open a skipped group and choose **Restore group** to return it to the plan.

[Warning review before approval, after approval, and after revocation](docs/warning-approval-capture.txt) · [ANSI capture](docs/warning-approval-capture.ansi)

### Cached analysis and saved reviews

`git sm` caches one validated analysis per worktree. An unchanged worktree
and index can reuse it without calling the AI backend. Press **[R] Reanalyze**
or run `git sm --replan` to request a fresh analysis. A cached analysis
contains no user approvals, skips, reordered groups, or edited messages.

Choose **[V] Save and exit** to save those review decisions explicitly.
**[Q] Cancel** leaves the review draft as it was. Cancelled analysis can still
be reused from the separate analysis cache.

```sh
git sm --resume                # Continue a saved review or recover execution
git sm --resume --dry-run      # Check state without executing
git sm session status          # Show validity, saved options, or recovery state
git sm session clear           # Remove both the draft and cached analysis
```

The files live in the worktree's Git metadata directory. They use private
permissions and atomic writes. They do not add worktree files or modify the
index. The cache and draft each use one bounded file. Git Smart removes stale
analysis and invalid review-only drafts when detected. An interrupted
execution checkpoint can remain for inspection even when Git cannot safely
resume it. Clear it after reviewing the current index and history.
Drafts from the earlier format need fresh analysis.

Both status and resume use the saved exclusions and commit limit. They show
the backend, model, and effort used to generate the saved plan. Changes to
generation preferences do not invalidate a validated plan. Generation overrides
apply to new analysis. Conflicting explicit exclusions or commit limits produce
an error. Request fresh analysis to change the scope. Git Smart checks HEAD, branch, index, relevant working-tree
changes, and the current safety policy before restoring the review. It
refuses to persist detected sensitive text and plans made with
`--allow-sensitive`. Session files omit raw patches and credential settings.

### Recover a saved execution

Resuming opens the review or recovery menu even if automatic mode is
configured. Use `git sm --resume --auto` to authorize automatic execution.
When a saved draft starts executing, Git Smart checkpoints each group. Before
a native Git commit it records the expected parent, staged index, and message.
If a hook or signer fails, it retains the staged changes and completed
commits. Open `git sm session status` for details, resolve the failure, then
run `git sm --resume` to review and retry. A commit that happened before its
completion checkpoint is recognized only when its parent, tree, index,
message, and remaining changes match. Git Smart stops if it cannot prove
what happened. For example, a crash during staging or a hook that changes the
index can require manual review and fresh analysis.

When local commits are complete and publication failed, use
`git sm --resume --push` to authorize a fresh publication attempt. This
revalidates the destination and refuses outgoing commits outside the saved
execution. It does not recreate the local commits. A successful execution
clears its draft. Checkpoints protect explicitly saved sessions. A fresh
batch started without a saved review does not create an execution checkpoint.

[Session status and hook failure terminal capture](docs/session-recovery-capture.txt)

### Rejected plans

Git Smart gives the model request-scoped unit IDs such as `U001`. It keeps
the internal Git fingerprints for execution and checks every returned
reference. Small requests also constrain unit IDs in the provider schema.
Excluded or sensitive units stay out of the model's input. If the complete
eligible context exceeds the size limit, Git Smart stops before sending it.

Git Smart collapses repeated copies of the same unit within one group.
Other semantic validation failures can trigger a targeted correction that
sends the rejected plan, diagnostic codes, and valid IDs to the same backend.
It does not resend the repository diff. The corrected plan must preserve
valid groups and pass the same validation. A missing required field or a
malformed response stops planning. No group can execute while the plan is
invalid.

The default is two correction requests per plan. Set
`[smart].plan_repair_attempts` to a value from 0 to 5, or override it with
`--repair-attempts N`. Zero disables model repair. Each correction is a
separate AI request. Backend transport retries still apply independently.
When repair stops in an interactive batch, select `R` to start a fresh plan,
`S` to run single-group smart add with the same exclusions and ordinary
approval, or `Q` to cancel.

Use `git smart --dry-run --debug --diagnostics` to emit sanitized JSON trace
records to stderr. These contain the schema version, context size, supplied
unit IDs, group counts, and validation and repair codes. The trace excludes
raw model output, prompts, patches, paths, credentials, and repository
fingerprints. Git Smart creates no diagnostic files. To keep a copy, redirect
stderr to a file you control and delete that file when finished. Treat any
other operational output in the same stream as local repository information.

### Validation and recovery

The batch matches remaining hunks against each fresh Git diff by file and
changed lines. It recalculates offsets for the current index. If it cannot
match the changes uniquely, it stops and asks you to reanalyze. Before each
commit it compares the real staged patch and index entries with the validated
temporary index. It reuses the planned message when they match. If a Git clean
filter changed an untracked file during staging, Git Smart requests a new
message from the staged diff and stops for review if the response has warnings.

The batch validates one staging operation at a time. It stops if a hook or
concurrent operation changes the expected commit tree, index, HEAD, or
remaining in-scope changes. Native Git hooks can change repository files as
usual. There is a brief handoff between the last validation and native Git
taking control, so run the batch without concurrent writers. A commit that
already succeeded stays in the repository. If a commit fails, inspect the
staged changes with `git diff --cached` and run `git sm` again for a fresh plan.

### Publish after a batch

```sh
git sm --auto --push
git sm --auto --push --exclude litellm/
git sm --dry-run --push
```

Publication is off by default. If enabled, Git Smart pushes once after the
batch. The remote defaults to `origin`. Set `--remote NAME` if the branch
tracks a different remote. The upstream determines the destination branch,
including when it differs from the local name. Use `--set-upstream` to
authorize remote branch creation. After a verified push, Git Smart uses
Git to set local tracking for a branch with no upstream.

Choose **[P] Enable publication** in the interactive plan if you started
without `--push`. Publication applies to this run. Interactive mode
previews outgoing commits and asks whether to push.
Automatic mode requires `--include-existing-commits` if the push would
include commits from before this run. Before and after the batch, Git Smart
checks the remote's advertised tip and validates that it is a known ancestor.
If your local repository lacks the required remote history, inspect it and
fetch manually. A dry run uses local tracking information only. It cannot
confirm live divergence, credentials, or branch existence.

The push uses one explicit branch refspec pinned to the verified commit.
It honors Git authentication and pre-push hooks. Git Smart uses Git's normal
non-fast-forward protection if the remote changes after validation. Failed
operations, an unresolved staged index, or sensitive paths withheld by the
safety check prevent publication. Independent groups skipped for semantic
review or by explicit exclusion can remain local. A refused or failed push
returns exit status `3` and preserves the local commits. Use `--no-push` to
override a configured publication default.

On an interactive terminal, Git displays its progress, remote messages, and
branch updates directly. Git Smart pauses its terminal animations during the
push and displays the publication summary afterward. Quiet and JSON modes
suppress transfer progress.

### Batch configuration

Set these in the trusted user configuration. Command-line flags take
precedence over these settings. A non-interactive run plans by default unless
you request or configure automatic mode. An explicit `--interactive` selects
the approval workflow when a terminal is available.

```toml
[smart]
mode = "interactive"  # or "auto"
# max_commits = 3
plan_repair_attempts = 2
# backend = "openai_compatible"

[smart.push]
enabled = false
remote = "origin"
allow_existing_unpublished_commits = false
```

## Terminal personality

Agent 86 is the default for terminal sessions. The remarks follow the
operation's actual progress. Set a different style for one command with
`--personality classic`, `--personality silent`, or `--personality agent86`.
Use `-q` or `--quiet` for the same concise output as `silent`.

| Mode | Output |
| --- | --- |
| `agent86` | Standard output with occasional spy-themed remarks. |
| `classic` | Standard operational output. |
| `silent` | Essential results, warnings, errors, and prompts. Explicit verbose and debug diagnostics remain available. |

Remarks are suppressed in `--json` and when input or output is redirected.
The default frequency allows one opening and one closing remark, with an
extra remark for certain warnings. Large batches use the same limit.

Example from an interactive test run:

```text
Commit confirmed: ce962ee0e552
And loving it.
```

Set persistent preferences in the user configuration:

```toml
[ui]
personality = "agent86"         # agent86, classic, silent
personality_source = "hybrid"   # hybrid, local, ai
```

- **Local** uses the curated message library only. It adds no prompt text,
  schema fields, or AI token usage for personality.
- **Hybrid** can request a short analysis remark in an existing operational
  response and uses the local library when a suitable remark is unavailable.
  When a local opening has already printed, such as in an automatic batch,
  the request skips the personality field.
- **AI** displays a suitable analysis remark when one is returned. Other
  events and rejected remarks are silent.

Personality never makes a separate AI request. Strict structured-output
providers receive a nullable field. Git Smart discards missing, malformed, or
unsafe display data from decoded responses before validating operational
fields. Model remarks use a restricted vocabulary and can describe only
analysis. If your provider rejects the extended schema, select `local` to
use the standard request format.

## Activity indicators

During a long operation Git Smart shows the current phase, elapsed time,
and the backend and timeout for an AI request. Batch commit positions refer
to the selected plan. Repair and transport retry counts come from the
operation in progress. These indicators do not estimate completion or
describe model reasoning. Progress labels use the same operational language in every personality mode.

```sh
git sm --spinner --no-title
git sc --no-spinner --title --no-elapsed-time
git sa --personality-source local
```

The inline spinner uses Braille frames with UTF-8 and ASCII frames otherwise.
It is suppressed when a stream is redirected, in `--json` and silent mode,
and on `TERM=dumb`. Title updates use the terminal's saved-title stack when
Git Smart recognizes xterm, VTE, or iTerm2. SSH, tmux, screen, Windows Terminal,
and other unrecognized terminals use inline feedback without title changes.
The phase clears before prompting or printing results, including after
Ctrl+C. A forced kill can prevent terminal cleanup.

[Simulated signing and publication terminal capture](docs/signing-terminal-capture.txt)

```toml
[ui]
personality = "agent86"
personality_source = "hybrid"
personality_frequency = "normal"
spinner = true
terminal_title = true
show_elapsed_time = true
```

`subtle` omits opening remarks, `normal` uses the standard cadence, and
`frequent` allows a second contextual caution. The activity label stays
the same throughout each phase.

For presentation settings, temporary CLI flags take precedence over
environment variables, saved user settings, and application defaults in that
order. Flags do not write the configuration file.

| Setting | Temporary flag | Environment variable |
| --- | --- | --- |
| Inline activity | `--spinner`, `--no-spinner` | `GIT_SMART_SPINNER` |
| Terminal title | `--title`, `--no-title` | `GIT_SMART_TERMINAL_TITLE` |
| Elapsed time | `--elapsed-time`, `--no-elapsed-time` | `GIT_SMART_SHOW_ELAPSED_TIME` |
| Personality | `--personality MODE` | `GIT_SMART_PERSONALITY` |
| Personality source | `--personality-source SOURCE` | `GIT_SMART_PERSONALITY_SOURCE` |
| Personality frequency | `--personality-frequency FREQUENCY` | `GIT_SMART_PERSONALITY_FREQUENCY` |

## Manage user configuration

```sh
git sm config
git sm config list --json
git sm config get ui.spinner
git sm config toggle ui.terminal_title
git sm config set ui.personality_source local
git sm config reset ui.spinner
git sm config path
git sm config edit
```

Use `git smart config` or `git sm config` from any directory. These commands
work locally without an AI backend. The interactive menu covers appearance,
backend, automatic execution, publication, and warning policy. `list` and `get` can emit JSON
and identify saved, default, and environment values. Sensitive values are
redacted.

`toggle` uses the saved value or its application default. It reports if an
environment variable still overrides the result. `reset` removes the
explicit assignment for one key. Changes such as enabling automatic commits
or publication, or changing an AI endpoint, require approval. Use `--yes`
when you intend to approve a sensitive change from a script.

Updates validate the candidate TOML, compare the original file under a
configuration lock, then replace it atomically. The editor works on a
temporary draft. Common table and single-line value layouts keep comments and
formatting. Use `edit` for layouts the targeted updater cannot safely change.
The editor uses `GIT_EDITOR`, global Git's `core.editor`, `VISUAL`, or
`EDITOR`, then falls back to `vi`. Use `config path` to find the active
XDG user configuration file.

## Command reference

| Option | Commands | Behavior |
| --- | --- | --- |
| `-h`, `--help` | All launchers | Show usage. Use `git sa -h` or `git sc -h` or `git sm -h` if Git intercepts `--help` for its manual lookup. |
| `--dry-run` | All | Perform analysis only. Takes precedence over `--yes`. |
| `--yes` | Both | Execute the recommendation only when there are no warnings and safety checks pass. |
| `--json` | All | Write one result to stdout. Use `--yes` with add or commit, or `--auto` with batch, to authorize execution. Progress and errors go to stderr. |
| `--backend NAME` | All | Select `codex`, `claude`, `ollama`, or `openai_compatible`. |
| `--model NAME` | All | Set the model for this invocation. |
| `--allow-sensitive` | All | Permit transmission of content that matches the sensitive path or content checks. Review it first. |
| `--verbose`, `--debug` | All | Show payload size and path count. Debug also shows the configured size limit. |
| `--personality MODE` | All | Override the terminal personality for this command. |
| `-q`, `--quiet` | All | Use silent mode. |
| `[PATH ...]` | Add | Give the model starting paths. The full eligible change set remains in scope. |
| `--all` | Add | Show details for every group. All groups are selectable by number by default. |
| `--interactive` | Add | Open the unit selector before approval. |
| `--exclude PATH` | Add, batch | Skip a literal file or directory in analysis and staging. Repeat for multiple paths. |
| `--amend` | Commit | Explicitly amend HEAD. |
| `--auto`, `--interactive` | Batch | Select automatic execution or interactive batch approval. |
| `--max-commits N` | Batch | Set a maximum number of commits in this run. |
| `--repair-attempts N` | Batch | Set the correction request limit from 0 to 5. |
| `--diagnostics` | Batch | Emit sanitized validation trace records to stderr. |
| `--push`, `--no-push` | Batch | Enable or disable publication. |
| `--remote NAME` | Batch | Override the publication remote. |
| `--include-existing-commits` | Batch | Permit automatic publication of existing unpublished commits. |
| `--set-upstream` | Batch | Permit remote branch creation and configure upstream tracking. |

`--all` and `--interactive` cannot be used with `--yes`. Without an interactive terminal, the default is analysis only. Exit status is `0` for successful analysis or execution, `1` for no eligible work, `2` for an error, and `130` for cancellation.

## Configure a backend

The configuration file is `${XDG_CONFIG_HOME:-$HOME/.config}/git-smart/config.toml`. See [config.example.toml](config.example.toml). Git Smart reads user configuration only.

| TOML setting | Purpose |
| --- | --- |
| `general.backend` | Default backend. Defaults to `codex`. |
| `general.context_bytes` | Maximum serialized context size. Defaults to 64,000 bytes. |
| `general.exclude` | Additional sensitive path globs. A match blocks the request unless explicitly overridden. |
| `smart_add.backend`, `smart_commit.backend` | Backend overrides for each command. |
| `smart_add.model`, `smart_commit.model` | Model overrides for each command. |
| `backends.codex.command` | Codex executable. Defaults to `codex`. |
| `backends.claude.command` | Claude Code executable. Defaults to `claude`. |
| `backends.*.model` | Model selected by the backend. Optional for CLI providers. Required for HTTP endpoints. |
| `backends.*.timeout` | Request timeout in seconds. Defaults to 120. |
| `backends.*.retries` | Retries for transport failures, timeouts, and compatible HTTP 429 or 5xx responses. Defaults to zero. |
| `backends.openai_compatible.base_url` | HTTP(S) endpoint base URL, including any required API path such as `/v1`. |
| `backends.openai_compatible.api_key_env` | Name of the environment variable containing the API key. Defaults to `GIT_SMART_API_KEY`. |
| `backends.openai_compatible.response_format` | `json_schema` by default. Use `json_object` if your endpoint supports JSON mode only. |

The command-line backend and model take precedence over environment variables, then per-command settings, then defaults. Command-specific models take precedence over backend model settings.

| Environment variable | Purpose |
| --- | --- |
| `GIT_SMART_BACKEND` | Select a backend for both commands. |
| `GIT_SMART_MODEL` | Override the backend model for both commands. |
| `GIT_SMART_CONTEXT_BYTES` | Override the context limit. |
| `GIT_SMART_API_KEY` | Default key variable for compatible endpoints. |
| `XDG_CONFIG_HOME` | User configuration root. |
| `NO_COLOR` | Disable ANSI colors. |
| `CODEX_HOME` | Codex authentication location, if configured. |

### Codex CLI

Authenticate Codex with your usual Codex login, then select `codex`. Git Smart targets Codex CLI 0.174.0. Verify the required flags with `codex exec --help` if you use a different version. The command runs with a separate working directory, read-only sandboxing, no approval prompts, shell tools disabled, user config and rules ignored, and ephemeral session mode. Codex receives the collected analysis data through stdin and can send it to its hosted provider.

### Claude Code CLI

Select `claude` to use an existing personal Claude Code login on Linux or WSL.
Run `claude auth login` if you need to sign in. The executable must expose the
flags for restricted print mode and structured JSON. Git Smart checks these
locally and verifies the login type before sending context. Sessions use an
empty temporary directory, tool and MCP restrictions, no project or user
settings sources, disabled hooks and skills, and no session persistence.
Git Smart declines detected managed policy and logins it cannot verify as
personal. The CLI restrictions control model access and do not replace OS
isolation of the installed executable.

```sh
git sm config set general.backend claude
git sc --backend claude --effort low
```

Optional settings include `backends.claude.command`,
`backends.claude.model`, and `backends.claude.reasoning_effort`.
For supported flags, see the [Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference).

### Ollama

Select `ollama` and set a model installed on the host. The default endpoint
is `http://127.0.0.1:11434/v1`. During interactive setup, Git Smart can list
installed models on a loopback endpoint through Ollama's model metadata API.

```toml
[general]
backend = "ollama"

[backends.ollama]
model = "your-ollama-model"
```

### LiteLLM and other compatible endpoints

Set the base URL and provider model name. Use HTTPS for remote endpoints and place the token in the specified environment variable through your usual secret manager or shell setup.

```toml
[general]
backend = "openai_compatible"

[backends.openai_compatible]
base_url = "https://litellm.example.com/v1"
model = "your-model-alias"
api_key_env = "GIT_SMART_API_KEY"
response_format = "json_schema"
```

For another service, use that service's chat completions base URL. Change `response_format` to `json_object` if necessary. Git Smart validates the response against its schema in either mode. Requests go only to the selected backend. Use the endpoint URL and your deployment settings to determine where the data goes, including whether a proxy forwards it upstream.

## Reasoning effort

Git Smart supplies a reasoning preference to Codex and to Claude Code when its CLI exposes `--effort`. Claude Code accepts requests for `low`, `medium`, `high`, and `xhigh` through Git Smart. Actual model support can vary. The HTTP backends omit reasoning parameters without a compatible model profile. These are
Git Smart defaults:

| Operation | CLI backend default |
| --- | --- |
| Smart add | `medium` |
| Smart commit | `low` |
| Batch planning | `medium` |
| Plan repair | `low` |
| Message regeneration | `low` |

```sh
git sc --effort low
git sa --effort high
git sm --effort low --repair-effort low
git sm --effort high
git sm config set smart.reasoning_effort low
git sm config reset smart.reasoning_effort
```

Use `--effort` for the initial request, `--repair-effort` for batch correction,
and `--regenerate-effort` for message regeneration. A planning override applies
only to planning. In a batch, correction and regeneration retain the selected
batch backend and model.

The precedence is CLI, operation environment variable, global environment
variable, explicit operation setting, explicit backend default, then the
application default. The operation variables are `GIT_SMART_ADD_EFFORT`,
`GIT_SMART_COMMIT_EFFORT`, `GIT_SMART_BATCH_EFFORT`,
`GIT_SMART_REPAIR_EFFORT`, and `GIT_SMART_REGENERATE_EFFORT`.
The global variable is `GIT_SMART_REASONING_EFFORT`.

Set `reasoning_effort` under `[smart_add]`, `[smart_commit]`, or `[smart]`.
Use `smart.repair_reasoning_effort` and `smart.regenerate_reasoning_effort`
for later batch requests, or `smart_commit.regenerate_reasoning_effort` for
interactive commit regeneration. Each backend also has a
`backends.<name>.reasoning_effort` setting. List and edit them under Backend in
`git sm config`.

- `auto` leaves the provider's reasoning parameter unset.
- `inherit` takes the selected backend's default instead of the operation
  default. If the backend has no saved override, its default is `medium`
  for Codex and `auto` for OpenAI-compatible endpoints.
- `none` requests disabling reasoning only where support is known.
- `minimal`, `low`, `medium`, `high`, and `xhigh` are preferences.
  Available settings depend on the model.

The Codex adapter uses an invocation override such as
`-c 'model_reasoning_effort="low"'`. It leaves your Codex config file in place.
The activity indicator labels a sent effort as requested. Git Smart does
not infer that a provider applied it.

An OpenAI-compatible endpoint receives no reasoning controls unless an exact
model profile declares support. This applies to LiteLLM routes and Ollama
models too. Configure only parameters supported by your endpoint and model.
For example:

```toml
[backends.openai_compatible]
reasoning_profiles = [
  "gateway-reasoner=reasoning_effort:low,medium",
  "local-model:8b=think:none,low,medium,high",
]
```

`think:none` sends `think: false`. A configured `think` level is sent as the
corresponding string. Boolean thinking is not treated as a reasoning level.
If support is unknown or an effort is unsupported, an explicit override
reports unmanaged reasoning. No provider or model is substituted.

Verbose and debug output show elapsed request time, backend dispatch attempts
and any reported token counts. JSON output includes these records under
`ai_usage`. Model and token fields are omitted when unavailable. Counts are
dispatch attempts from Git Smart and can differ from a provider's internal
calls. Capability checks and reporting add no AI requests.

Git Smart does not automatically escalate reasoning effort. Repair still uses
its own effort and its configured attempt limit. Lower effort can trade depth
for shorter responses or lower token use, but it does not change deterministic
Git or security checks.

To run an opt-in comparison against the same temporary changes:

```sh
python3 scripts/benchmark-effort.py --live low medium high
```

This uses the selected batch backend and consumes real AI usage. The benchmark
reports validation, unit coverage, one known grouping check, elapsed time, and
available usage. The grouping check is a fixture expectation and does not
measure overall plan quality.

## Safety, privacy, and limitations

- Smart add sends the staged diff, candidate patches, eligible untracked text, paths, and your starting paths. Smart commit sends the staged diff, staged paths, recent commit subjects, amend status, and any regeneration guidance. The batch planner sends eligible staged and unstaged context and recent commit subjects in one request. Binary contents are omitted from model input. Batch analysis can be cached in private worktree metadata. See [Cached analysis and saved reviews](#cached-analysis-and-saved-reviews).
- Sensitive path patterns and content checks run before transmission, including in dry runs. These checks can miss secrets. Treat source code, paths, and commit history as data that may require review before transmission. The backend can have its own retention policy.
- Git Smart validates structure, references, repository state, and Git patch applicability. The model advises on semantic grouping. It cannot guarantee that a proposed commit builds, passes tests, or is logically complete.
- Staging validates the selected patch in a temporary index. It checks the resulting index entries, obtains Git's index lock, rechecks the original state, and atomically replaces the original index. Git objects can be written during validation even if the index update fails.
- Commit rechecks the index, HEAD, and relevant diff immediately before handing off to native Git. A concurrent writer can still act during that handoff. Avoid running another Git writer while approving a commit. Hooks can modify files, the index, and the commit message according to normal Git behavior.
- Finish conflict resolution, merges, rebases, cherry-picks, reverts, and bisects before using these commands. Changed submodules need manual staging. Git Smart declines merge-commit amendments.
- Git Smart stops when complete context exceeds the configured limit. To proceed, stage a smaller commit with Git or raise the limit if the backend can handle it. An add starting path is a hint and does not reduce the data sent.
- Git may run configured filters during ordinary Git operations. Use Git Smart in repositories whose Git configuration and hooks you trust.

## Troubleshooting

- **Alias conflict.** Review the named global alias. Decide whether to keep it before rerunning the installer.
- **No manual entry.** Use `git sa -h`, `git sc -h`, or run the launcher directly with `--help`.
- **No staged changes.** Use `git sa` or stage some files with native Git.
- **Stale analysis or locked index.** Let the other Git operation finish and rerun the command.
- **Backend unavailable.** Run `git sm doctor` to check local setup. Verify the CLI login or check the HTTP endpoint, token, model, and JSON format. Use `--debug` for redacted size diagnostics.
- **Sensitive content withheld.** Review the repository-relative paths and any other sources listed below the error. If you decide the provider may receive the material, rerun with `--allow-sensitive`.

## Update or uninstall

After updating the source checkout, rerun `./install.sh` to verify the links and aliases. Existing user settings stay in place.

Run `./uninstall.sh` to remove this checkout's launchers and matching project aliases. Add `--remove-config` to remove the user configuration. Uninstall keeps the source repository.

## Develop and test

The shell launchers call Python modules in `src/git_smart`. Git state and patch handling live in `git.py`, `staging.py`, and `commit.py`. The CLI and terminal helpers live in `cli.py` and `ui.py`. Backends implement the same structured analysis interface. Edit the prompts and schemas in `prompts/` and `schemas/`.

```sh
python3 -m unittest discover -s tests -v
sh -n install.sh
sh -n uninstall.sh
git diff --check
```

See the [captured installer walkthrough](docs/install-capture.txt) for a fresh install, a narrow terminal, and an upgrade. The [ANSI capture](docs/install-capture.ansi) retains the terminal colors. The tests use temporary repositories, homes, and bare remotes. They use mocked backends and make no AI requests. To see the interactive test transcript, run:

```sh
GIT_SMART_SHOW_DEMO=1 python3 -m unittest discover -s tests -v
```

### Contribute a remark or an illustration

Add short, single-line remarks to
[`personality_messages.py`](src/git_smart/personality_messages.py) under the
event that actually happened. Keep warnings and errors meaningful without
the remark. Add new events at presentation call sites after the corresponding
Git result is confirmed. Keep the optional AI instructions in
[`prompts/personality.md`](prompts/personality.md) and its response schema in
[`schemas/personality.json`](schemas/personality.json).

The original SVGs include the [Agent 86 icon](assets/icon.svg),
[dark wordmark](assets/logo.svg), [light wordmark](assets/logo-light.svg),
[fedora](assets/fedora.svg), and [shoe phone](assets/shoe-phone.svg).

Git Smart is an independent project with a fond nod to the 1965 television
comedy *Get Smart*. It has no affiliation with the series or its rights holders.
