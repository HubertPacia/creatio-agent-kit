# First task template

- **What it proves:** the full write-read-verify loop on a fresh installation (package build, push, probe, OData backend case, evidence manifest, and cleanup) before any real task runs.
- **How long it takes:** one push of 7-13 minutes on the 8.3.2 test site (416-900 s measured across benchmark pushes), plus a few minutes for planning, probing, the backend case, and package removal.
- **What is left afterwards:** nothing on the site (`UsrFirstTask` is unlocked and deleted, zero test rows remain); the task folder stays on disk as the worked example.
- **How to start:** copy this folder to `<paths.tasks>/000-first-task/` (using `paths.tasks` from `project.json`) and run the `creatio-author` skill on it.
