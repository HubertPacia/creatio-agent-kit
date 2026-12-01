Draft (2026-12-01) until the maintainer answers S56 question 1.

# Security policy

## What to report

- A way to make the kit leak or misuse a credential: the site passwords, tokens or OAuth secrets that live in a
  `project.json` or in clio's settings.
- A way to make a tool write to a site the project does not allow: a bypass of `environment.kind`, `environment.mayBreak`
  or the dry run of a writer.
- A tool description, a recipe, a skill or a fact that carries an instruction aimed at the model instead of describing the
  tool (prompt injection through the kit's own content).
- A package, a schema file or a site answer that makes a toolkit run code or write outside the folders it was given.
- A real name (a client, a site, a prefix) that reached published content.

Not a vulnerability: a site that refuses a call because of its own rights, a failing test, a missing feature.

## Where

<to be decided by the maintainer: question 1 of S56> for the private channel (a private advisory of the hosting
repository or a mailbox). Until then, do not open a public issue with the details of a flaw.

Include the version or commit of the kit, the agent and client in use, the steps, and the output (without credentials).

## Supported versions

Only the current main branch; the kit has no numbered releases yet.

## Response time

<to be decided by the maintainer: question 1 of S56>

## License

<to be decided by the maintainer: question 1 of S56>

## What the kit does and does not promise

The controls are listed in [THREAT-MODEL.md](THREAT-MODEL.md), with the ones that do not exist: signed releases, a
scanner in CI, a sandbox for agent-written code.
