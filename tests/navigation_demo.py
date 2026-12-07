"""Interactive fixture for demonstrating screen replacement without Git or AI."""

import os
import sys
from pathlib import Path

import terminal_demo
from git_smart import batch, batch_view


class FixtureRepo:
    root = Path.cwd()

    def git(self, command, *args, check):
        if command == "config":
            return b""
        assert command == "var"
        variable, = args
        if variable == "GIT_PAGER":
            return os.getenv("GIT_PAGER", "less").encode()
        if variable == "GIT_EDITOR":
            return os.getenv("GIT_EDITOR", "vi").encode()
        raise AssertionError(variable)


def main():
    groups, snapshot, units = terminal_demo.fixture()
    if "--selection-demo" in sys.argv[1:]:
        groups[1].warnings.append(batch.warning(
            "invalid-patch", "BLOCKING", "patch_validation", "The proposed patch failed local validation.",
        ))
    if "--approval-demo" in sys.argv[1:]:
        worker = groups[6]
        worker.warnings.append(batch.warning(
            "worker-state", "REVIEW_REQUIRED", "generated_files",
            "The worker configuration may include machine-specific state.",
            group=worker.id, units=worker.units, resolution="Review the worker configuration before approving.",
        ))
        media = groups[7]
        media.warnings[-1]["units"] = [media.units[0]]
    view = batch_view.PlanView(groups, snapshot, units, withheld={"gateway/.env.example": "filename"},
                               unit_refs={unit.id: unit.id for unit in units})
    decision, _ = batch_view.approve(FixtureRepo(), groups, view, None)
    if decision == "q":
        print("Batch cancelled.\nNo changes were staged or committed by Git Smart.")
        return 130
    print("Demo complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
