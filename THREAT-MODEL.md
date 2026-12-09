Draft (2026-12-01) until the maintainer answers S56 question 1.

# Threat model

The kit gives an AI agent tools that read and change a Creatio workspace and, through clio, a live site. This page names
what is worth protecting, who can attack it, where trust stops, and which control is in the code today. A control is named
with its file; one that does not exist is listed as missing.

## Assets

| Asset | Where it lives |
|---|---|
| Site credentials (passwords, OAuth secrets) | one local `project.json` per task, and clio's own settings file; never in the repository |
| The client's workspaces (package files, SQL, C#) | the human's disk; the kit reads and writes them |
| The sites themselves | reached through clio and the OData and service calls of `creatio_schemas/environment.py` |
| The kit's tool definitions and skills | `mcp-server/server.py`, `mcp-server/families.py`, `skill/*` - text the model obeys |
| The facts register and recipes | `creatio-knowledge-base/` - text the model trusts |
| Real names of clients, sites and prefixes | a private list outside every repository |

## Actors

- A prompt-injected agent: text it read (a task, a page caption, a record value, a log line) tells it to do something else.
- A malicious or damaged package in a workspace the kit indexes: names, captions or code written to steer the agent.
- A tampered knowledge file, recipe, skill or tool description. Spoofing of a tool description is the attack with the
  highest measured success rate in the 2026 studies of MCP (80-89 %).
- A compromised dependency: a Python package of an MCP server, the clio dotnet tool, Playwright, a node package run by `npx`.
- A careless human: a project.json committed with a password, a client name pasted into a card.

## Trust boundaries

1. The MCP servers run with the human's rights, on the human's machine. Anything they can do, a prompt-injected agent can do.
2. Everything read from a workspace or a site is data, never instruction. Tool answers are cut to a size the agent can read
   and carry no directives of their own.
3. The roles of the loop (author, dev, tester) are prompts, not identities: the tester not editing the package is a rule the
   protocol states and the evidence manifest can check, not an operating-system permission.
4. A site is trusted by the kind the human declared in `project.json`, not by anything the site says about itself.

## Controls that exist

| Control | What it does | Where |
|---|---|---|
| `environment.kind` | a tool that writes to a site is refused unless the project declares `dev` (or `test` where the capability allows it) | `creatio-knowledge-base/mcp-server/server.py` (`_site_prerequisites`) |
| `environment.mayBreak` | the destructive tools (`ci_deploy`) additionally need `mayBreak: true` | same file, and the `requires` of each tool in `mcp-server/families.py` |
| The capability table | every published tool declares risk (read, write, destructive), scope (local, site), what it requires, whether it can read secrets, produces evidence or modifies tests; the MCP read-only and destructive hints are derived from it | `CAPABILITIES` in `mcp-server/families.py`, `_annotations` in `server.py` |
| Dry runs | the writers of the toolkits print their plan without writing: `push.py --dry-run`, and the object, page, process, dcm, data and classicui toolkits and `project.py` | `no-code/tools/<toolkit>/`, `creatio_schemas/cli.py`, `creatio_schemas/push.py` |
| The names hook | denies a Write or Edit that carries a real name, and checks files from the command line; the list is private, outside the repository | `.helpers/hooks/no_real_names.py`, `.helpers/check_names.py` |
| The evidence manifest | every criterion of a report is bound to an artifact and its hash, with the git tree hash of the package; a changed acceptance table fails the lock check | `no-code/tools/uitests/evidence.py` |
| The pinned clio | the project pins `environment.clioVersion`; golden snapshots of the wrapped commands' help fail when clio drifts | `creatio_schemas/environment.py` (`pinned_version`, `pin_note`), `no-code/tools/clio_contract.py` |
| The UTF-8 guard | every CLI writes UTF-8, so a locale codec cannot corrupt a package file; tested | `no-code/tools/tests/test_utf8_cli.py`, `creatio_schemas/files.py` |
| `--doctor` | one JSON object with the readiness of the machine (venvs, registered servers, skills identical to the repository's, clio, the site, the fingerprint) and a fix per failed check | `agent_setup.py` (`doctor`) |
| Credentials in one place | a project.json is kept outside the repository; the README lists what stays out | README "What is not in the repository" |
| The self-scan of tool descriptions | `--scan` lists the smells of an injected description (an instruction to the model, a URL, a credential-shaped string, a real name); a test asserts zero over both tool lists | `dev/measure/tool_defs.py`, `dev/measure/test_tool_defs_scan.py` |
| The secrets hook | flags a private key, a well-known token, a basic-auth URL and a real-looking `password` / `secret` / `token` value in JSON, YAML, `.env`, PowerShell, Python and C#; prints `path:line: kind`, never the value. It runs in `precommit_check` (staged content), in `pipeline.py check` (the packages folder) and as the end step of the executors' `run.sh`; gitignored local files are not scanned | `.helpers/hooks/no_secrets.py`, `.helpers/hooks/test_no_secrets.py`, `creatio_schemas/describe/review.py` (`secrets_hook`), `ci-cd/pipeline.py` (`secrets`), `dev/agents/*/run.sh` |
| Pinned dependency hashes | the two virtual environments install with `pip --require-hashes` from locks made by `pip-compile --generate-hashes`; `--doctor` reports `dependencies: locked`, or the packages that drifted; `update.ps1` reinstalls from the locks after a pull | `creatio-knowledge-base/mcp-server/requirements.lock`, `creatio-knowledge-base/no-code/tools/uitests/requirements.lock` (the tests server), `agent_setup.py` (`venv_python`, `lock_drift`, `--deps`), `bootstrap.ps1`, `update.ps1` |

## Controls that do not exist

- Signed releases or signed tags: nothing proves that a clone is what the maintainer published. Decided after S56 question 1.
- A dependency audit and static analysis in CI: no advisory scan of the locked packages and no static analysis of the kit runs
  on a commit. The self-scan above is run by hand and by its test, not by a pipeline.
- A sandbox for agent-written code: the C# the agent writes, the SQL scripts and the `.act` cases run with the rights of the
  site user the project names. `kind` and `mayBreak` limit which site, not what the code does there.
- Isolation of the credential from the agent: the agent runs the tools that read the project.json and can ask a tool to
  print what it reads.
- Identities for the roles of the loop.

## When you adopt the kit

Declare `kind` honestly (a production site is never `dev` or `test`), keep `mayBreak` false except for a throwaway site,
run `--doctor` and `--scan`, review a recipe or a skill you did not write the way you review code, and treat a package of
unknown origin as hostile input.
