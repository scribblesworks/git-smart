"""Display-only fixture. Run from inside a Git repository."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from git_smart import ui
from git_smart.git import Repo
from git_smart.screens import Screens

PATCH = """diff --git a/arcane/compose.yaml b/arcane/compose.yaml
--- a/arcane/compose.yaml
+++ b/arcane/compose.yaml
@@ -18,4 +18,4 @@ services:
     environment:
-      APP_URL: ${APP_URL}
-      WORKERS: 2
+      ARCANE_APP_URL: ${APP_URL}
+      WORKERS: 4
     restart: unless-stopped
diff --git a/infra/versions.tf b/infra/versions.tf
--- a/infra/versions.tf
+++ b/infra/versions.tf
@@ -4,3 +4,3 @@ terraform {
   required_version = ">= 1.7"
-  source = "registry.example.test/shared/worker?ref=v2.3.4&platform=linux&arch=amd64&feature=scheduler"
+  source = "registry.example.test/shared/worker?ref=v2.4.0&platform=linux&arch=amd64&feature=scheduler"
 }
diff --git a/docs/setup.md b/docs/setup.md
--- a/docs/setup.md
+++ b/docs/setup.md
@@ -12,3 +12,3 @@ Deployment
 Use a configuration file.
-Start the worker with two concurrent jobs.
+Start the worker with four concurrent jobs.
 Check the service logs for details.
"""

if __name__ == "__main__":
    with Screens(diff={"renderer": sys.argv[1] if len(sys.argv) > 1 else "builtin"}) as screens:
        ui.review_diff(screens, Repo(), PATCH, "Proposed changes · Group [1]")
    print("Returned to shell.")
