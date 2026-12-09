---
description: Generator certification - the matrix of generator kinds by platform build, keyed by the generator's source hash and the build; status, check (fails on stale cells), render into COMPATIBILITY.md, hashes, record of a live round-trip run.
---

# Generator certification

Run from the toolkit folder.

```text
py -3 certify/certify.py status [--project <project.json>]
py -3 certify/certify.py check [--project <project.json>]
py -3 certify/certify.py render [--project <project.json>]
py -3 certify/tests/test_certify.py
```

The default view uses the 8.3.2 baseline. Pass a project to use its declared
`environment.platformVersion` exactly. A declared build without evidence shows
`never`. An unspecified project build shows `stale (build unknown)` for kinds with
prior evidence. `check` fails on stale cells and names them in its output. The self-test prints the stale cells of the repo's own
records and fails on them only with `CERTIFY_STRICT=1` (a release check): a generator edit does not turn
the default suite red.

## Record a manual run

Run `certify.py hashes` before generating the artifacts. Capture the hashes with the
evidence from the install. Export the readback package and run:

```text
py -3 certify/certify.py record --project <project.json> --evidence <evidence.json> --compare <sent package> <readback package>
```

This command compares local folders and writes one record per supplied kind under
`dev/certification`. It returns success when all ten current cells are certified.
Regenerate the compatibility table with `render` after recording the results.

The evidence JSON has a `site_fingerprint` field containing a SHA-256 digest and a
`cells` object keyed by generator kind. Each cell supplies the original `source_hash`,
the `scenario`, an `items` list of names from the packages, an `installed` boolean,
and a `readback` summary. Use generic artifact names and keep site identifiers out
of evidence. Set `runtime` to the result of an executed case when available. For
Classic UI, supply runtime evidence only after an `.act` case renders the page.

Scenarios are `create`, `modify`, `replace`, `localise` and `complex`. Use the complex
scenario with the matching `shape` field for the following kinds.

| Kind | Shape | Artifact to send and read back |
| --- | --- | --- |
| rule | `replacing-rule-patch` | A replacing rule layer that patches a rule defined in a lower layer |
| page-freedom | `shared-cell` | A page containing two distinct inserts at the same grid coordinates |
| process | `script-task` | A process with a script task and its script body |

The 8.3.2 baseline imports the earlier create runs. The original site fingerprint
was unavailable, so its records use `none`. Their source hashes date from the import.
