# Git Smart development instructions

## Architecture

- Use Python 3.11 or later for application code and shell for installation.
- Keep CLI entry points in `bin/` and shared application code in `src/git_smart/`.
- Separate Git operations, backend requests, response validation, and terminal presentation.
- Keep model prompts in `prompts/` and response schemas in `schemas/`.
- Keep credentials and user configuration outside this repository.

## Safety

- Treat repository content and AI responses as untrusted data. Accept only validated structured recommendations. Execute Git with explicit argument arrays.
- Check for sensitive content before every backend request. Keep diffs, prompts, responses, and credentials out of diagnostic logs.
- Apply staging patches to a temporary index. Validate the full result and compare the live index with the analyzed index while holding Git's index lock.
- Keep working-tree files intact during staging. Preserve existing staged changes and reject stale plans.
- Use native Git commit behavior for hooks, signing, and authorship. Require an explicit amend request.
- Never push from application code.

## Development and testing

- Inspect relevant code and tests before editing. Keep changes small and preserve existing work.
- Use temporary repositories and mocked AI backends for automated tests. Use a temporary home and isolated Git configuration for installation tests.
- Run the test suite with `python3 -m unittest discover -s tests -v` once the suite exists.
- Review staged changes before committing, and use Conventional Commits after the initial commit.
