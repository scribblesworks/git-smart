# Git Smart

Git Smart provides two independent commands. `git sa` recommends and stages one group of related changes. `git sc` proposes a Conventional Commit message for the staged changes. Git Smart asks for approval before making changes in an interactive terminal.

## Install

Git Smart requires Git 2.34 or later and Python 3.11 or later. It runs on Linux and WSL. The installer uses the Python standard library and needs no package manager or root access.

```sh
cd ~/git/git-smart
./install.sh
```

The installer links `git-smart-add` and `git-smart-commit` into `~/.local/bin`, registers the global aliases `sa`, `sc`, `smart-add`, and `smart-commit`, and creates the user configuration if it is absent. The links point to this checkout. Keep it at the same location. The installer stops if a destination link or global alias conflicts with an existing one.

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

### Review a staging group

Smart add collects staged changes, unstaged tracked patches, and untracked files that Git does not ignore. With staged changes present, it asks the model to find complementary work. Starting paths are relative to the current directory. They guide the analysis and can lead to recommendations outside those paths.

Example from a temporary repository with a mocked backend:

```text
Analyzing working tree and index (codex)…
Found 2 logical change group(s).

[1] Add session retention (recommended)
  ~ 'auth.py' (1 of 2 hunks)
  Keep the session available after token refresh.

[2] Adjust diagnostics

Number selects  [D] Diff  [H] Hunks  [R] Reanalyze  [Q] Cancel [recommended]: 1
Selected units:
  'auth.py' (hunk)
Stage these units? [y/N]: y
Staged 1 unit(s). 0 full file(s), 1 partial hunk(s).
```

Select a group by number, or press Enter to select the recommendation. Use `D` to preview the selection and `H` to review or toggle individual units. In the unit menu, enter a number to toggle a unit or `D number` to inspect it. Use `R` to read current changes and request a new analysis. Only the approved selection is staged.

Git Smart uses zero-context Git hunks to separate edits that have unchanged lines between them. Adjacent or overlapping edits can form one hunk. If the model flags a mixed hunk, you can select the whole hunk, leave it unstaged, or cancel and use `git add -p` for manual review. Git Smart handles binary changes, deletions, mode changes, symlinks, and untracked files as whole-file units. A rename can appear as a deletion and an addition. Review both sides before staging.

### Review a commit message

Smart commit uses the staged patch and up to 12 recent commit subjects. Use `E` to edit in the configured Git editor, `R` to regenerate with optional guidance, and `D` to review the staged diff. When warnings are present, use `C` to continue explicitly. A failed Git state check always requires a new analysis.

```text
Proposed commit message

fix(auth): preserve sessions during refresh

Keep the session available while the token refreshes.

[Y] Commit  [E] Edit  [R] Regenerate  [D] Diff  [Q] Cancel:
```

The command uses native Git commit behavior for authorship, hooks, and signing. The generated message supplies the commit text, so Git's template is skipped. `--amend` compares the index with the previous commit's parent and warns if a local remote-tracking ref contains HEAD. Remote-tracking refs reflect the last fetch. Git Smart does not contact Git remotes.

## Command reference

| Option | Commands | Behavior |
| --- | --- | --- |
| `-h`, `--help` | Both launchers | Show usage. Use `git sa -h` or `git sc -h` if Git intercepts `--help` for its manual lookup. |
| `--dry-run` | Both | Perform analysis only. Takes precedence over `--yes`. |
| `--yes` | Both | Execute the recommendation only when there are no warnings and safety checks pass. |
| `--json` | Both | Write one result to stdout. Use `--yes` to authorize execution. Progress and errors go to stderr. |
| `--backend NAME` | Both | Select `codex` or `openai_compatible`. |
| `--model NAME` | Both | Set the model for this invocation. |
| `--allow-sensitive` | Both | Permit transmission of content that matches the sensitive path or content checks. Review it first. |
| `--verbose`, `--debug` | Both | Show payload size and path count. Debug also shows the configured size limit. |
| `[PATH ...]` | Add | Give the model starting paths. The full eligible change set remains in scope. |
| `--all` | Add | Show details for every group. All groups are selectable by number by default. |
| `--interactive` | Add | Open the unit selector before approval. |
| `--exclude PATH` | Add | Skip a literal file or directory in analysis and staging. Repeat for multiple paths. |
| `--amend` | Commit | Explicitly amend HEAD. |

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
| `backends.*.model` | Model selected by the backend. Optional for Codex. Required for compatible endpoints. |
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

### Ollama

Use the compatible backend with your Ollama host and a model that is installed on that host.

```toml
[general]
backend = "openai_compatible"

[backends.openai_compatible]
base_url = "http://localhost:11434/v1"
model = "your-ollama-model"
response_format = "json_object"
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

## Safety, privacy, and limitations

- Smart add sends the staged diff, candidate patches, eligible untracked text, paths, and your starting paths. Smart commit sends the staged diff, staged paths, recent commit subjects, amend status, and any regeneration guidance. Binary contents are omitted from model input. The application keeps no persistent analysis cache.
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
- **Backend unavailable.** Verify Codex authentication or check the compatible endpoint, token, model, and JSON format. Use `--debug` for redacted size diagnostics.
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

The tests use temporary repositories and homes. They use mocked backends and make no AI requests. To see the interactive test transcript, run:

```sh
GIT_SMART_SHOW_DEMO=1 python3 -m unittest discover -s tests -v
```
