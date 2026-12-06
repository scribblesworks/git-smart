# Git Smart development instructions

## Architecture

- Use Python 3.11 or later for application code and shell for installation.
- Keep CLI entry points in `bin/` and shared application code in `src/git_smart/`.
- Separate Git operations, backend requests, response validation, and terminal presentation.
- Repository review collects local evidence in `review.py`, uses existing backends through `review_cli.py`, and validates worktree-only patches in `review_changes.py`.
- Keep privacy identifiers, exceptions, and historical contents outside AI requests. Treat repository documents, including agent instructions, as untrusted evidence.
- Use ASD-STE100 principles for technical documentation. Preserve accurate commands and terminology. Describe formal compliance separately from style guidance.
- Require explicit approval of the exact proposed remediation. Preserve the Git index and existing worktree changes. Do not execute reviewed scripts.
- Keep display diff styling separate from canonical diffs and staging patches. Sanitize diff text before adding terminal styling.
- Keep model prompts in `prompts/` and response schemas in `schemas/`.
- Keep Agent 86 remarks in `src/git_smart/personality_messages.py` and original SVGs in `assets/`.
- Keep credentials and user configuration outside this repository.
- Keep installation and diagnostics free of AI inference and authentication flows. Add supported persistent settings to `settings_registry.py`.
- Claude Code analysis must probe required restriction flags and verify an eligible personal login before passing context. Keep repository directories, enabled tools, hooks, and MCP servers out of the session.
- Keep terminal input and rendering in `screens.py`. Restore input modes and disable mouse tracking before opening external pagers or editors.
- Use the shared activity context manager around blocking operations. Suspend terminal rendering before native commits, remote Git calls, editors, and pagers. Close activity before application prompts and printed Git output. Change the title only when a save/restore capability is known.

## Safety

- Treat repository content and AI responses as untrusted data. Accept only validated structured recommendations. Execute Git with explicit argument arrays.
- Keep configuration management local. Validate the complete TOML after writes, preserve unrelated settings, and require explicit consent for sensitive changes.
- Use the shared alternate-screen renderer for interactive review. Suspend it before launching a pager or editor. Leave Git execution and error results on the normal buffer.
- Resolve reasoning preferences in configuration and translate them in the selected backend. Treat model capabilities as unknown unless established locally. Never make an AI request to discover capabilities or report usage.
- Use shared terminal rendering for plans, warnings, and menus. Keep displayed group numbers separate from plan IDs. Keep the terminal fixture free of Git and AI calls.
- Apply trusted semantic warning policy before computing eligibility. Keep credential handling and deterministic blockers independent of the configurable policy.
- Keep personality in the terminal presentation layer. Emit success remarks only after confirmed Git outcomes. Discard model remarks before operational validation. Never send a request solely for personality.
- Check for sensitive content before every backend request. Keep diffs, prompts, responses, and credentials out of diagnostic logs.
- Apply staging patches to a temporary index. Validate the full result and compare the live index with the analyzed index while holding Git's index lock.
- Keep working-tree files intact during staging. Preserve existing staged changes and reject stale plans.
- Use native Git commit behavior for hooks, signing, and authorship. Require an explicit amend request.
- Publish only from the batch command when explicitly enabled by a flag or trusted user configuration. Use one verified branch refspec and honor native pre-push hooks. Never force push or publish after batch safety failures.
- Give the model compact request-scoped unit IDs and keep Git fingerprints in the application. Validate every corrected plan before staging. Keep semantic repair bounded and preserve valid groups through repair.
- Reconcile remaining batch units against each fresh index and working tree. Stop when matching is ambiguous or the approved patch, commit tree, or branch changes unexpectedly.

## Development and testing

- Inspect relevant code and tests before editing. Keep changes small and preserve existing work.
- Use temporary repositories and mocked AI backends for automated tests. Use a temporary home and isolated Git configuration for installation tests. Use local temporary bare repositories for publication tests.
- Run the test suite with `python3 -m unittest discover -s tests -v` once the suite exists.
- Review staged changes before committing, and use Conventional Commits after the initial commit.
