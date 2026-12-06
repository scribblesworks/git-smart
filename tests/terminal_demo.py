"""Render an eight-group fixture. This module opens neither Git nor an AI backend."""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from git_smart import batch, batch_view, staging


def fixture():
    units = []
    groups = []

    def group(description, subject, files, *, depends=(), warnings=()):
        key = f"G{len(groups) + 1:02}"
        selected = []
        for entry in files:
            path, kind = entry if isinstance(entry, tuple) else (entry, "file")
            identifier = f"unit-{len(units) + 1}"
            patch = b"@@ -1 +1 @@\n-old\n+new\n" if kind == "hunk" else b""
            units.append(staging.Unit(identifier, path, kind, b"fixture", patch=patch))
            selected.append(identifier)
        groups.append(batch.Group(key, description, tuple(selected), depends, False,
                                  subject + "\n", list(warnings)))

    group("TLS deployment", "feat(admin): add a TLS-enabled Compose deployment",
          [".gitignore", "admin/compose.yaml"])
    group("Archive service", "feat(archive): add the document archive service", ["archive/compose.yaml"])
    group("Logging", "chore(logging): forward worker and network service logs to GELF",
          [("media/compose.yaml", "hunk"), "network/compose.yaml"])
    group("Shared build directory", "chore(build): mount the shared Docker builds directory",
          ["build/compose.yaml"], warnings=[batch.warning(
              "host-files", "ADVISORY", "behavioral_risk",
              "Expands the container’s access to host files. Check that the build directory contains only shared inputs.",
          )])
    group("Local inference services", "feat(inference): add CPU and GPU services", ["inference/compose.yaml"])
    group("Inference gateway", "feat(gateway): connect the API gateway to local inference",
          ["gateway/README.md", "gateway/compose.yaml", ("gateway/config.yaml", "new")], depends=("G05",))
    group("Isolated worker", "feat(worker): add an isolated background worker",
          ["worker/compose.yaml"], depends=("G05",), warnings=[batch.warning(
              "worker-resources", "ADVISORY", "behavioral_risk",
              "Background jobs share inference capacity with interactive requests.",
              units=(f"unit-{len(units) + 1}",),
              resolution="Check available capacity before enabling concurrent jobs.",
          )])
    group("Media worker integration", "feat(media): queue automatic disc imports for the media worker",
          [("media/compose.yaml", "hunk")] * 6 + [
              f"media/config/hooks/hook-{index}.sh" for index in range(1, 7)
          ], depends=("G05",), warnings=[
              batch.warning("automated-imports", "ADVISORY", "behavioral_risk",
                            "Automatically imports discs before someone can review their contents."),
              batch.warning("runtime-files", "REVIEW_REQUIRED", "generated_files",
                            "Some hook files may contain generated runtime state.",
                            resolution="Review the files before approving this group."),
          ])
    snapshot = SimpleNamespace(staged=b"", staged_paths=(), units=units)
    return groups, snapshot, units


def main():
    groups, snapshot, units = fixture()
    view = batch_view.PlanView(groups, snapshot, units, withheld={"gateway/.env.example": "filename"})
    decisions = batch.schedule(groups, set(), False, None)
    view.plan(decisions)
    batch_view.main_menu(view, sum(status == "eligible" for status in decisions.values()))
    print("Selection [Q]:", flush=True)


if __name__ == "__main__":
    main()
