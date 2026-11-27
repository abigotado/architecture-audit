# architecture-audit

Agent-first modular architecture audit: an agent skill that measures whether a
codebase's module boundaries hold by construction, scores them out of 100 and
writes a staged remediation plan.

The skill comes from [Somnio AI Tools](https://github.com/somnio-software/somnio-ai-tools)
and is kept in sync with it in both directions. This repository carries the
latest version, including fixes that are still under review upstream, and
installs it on its own, without the Somnio CLI.

## What the audit does

The audit applies a written standard (`references/architecture-standard.md`):
module roles, an allowed-dependency matrix, ten rules and five anti-patterns,
in proportion to the codebase's measured size profile (Compact, Standard or
Large). It maps every module, extracts the import graph with a fixed,
self-verifying script (Dart/Flutter, TypeScript/JavaScript and Python; other
stacks by hand), inspects composition and navigation, checks which rules tools
enforce, and scores four contours with a maturity band. The remediation plan
puts minimal control first, then cycles, then dependency direction.

It is read-only: it never edits the audited repository and never runs its
linters, tests or builds. It writes only under `reports/` in the audited
repository:

- `reports/<YYYY-MM-DD>-<project>-architecture-audit.md` and `.json`, the report;
- `reports/.artifacts/architecture-audit/`, per-step artifacts and graph data;
- `reports/.history/last_architecture_scores.json`, the trend read by the next run.

## Install

Requires Python 3.10 or newer and git.

```bash
git clone https://github.com/abigotado/architecture-audit.git
```

```bash
cd architecture-audit
```

```bash
python3 scripts/install.py install --provider claude
```

| Provider | Installs into | Subagent model tiers |
| --- | --- | --- |
| `claude` | `~/.claude/skills/architecture-audit` | `cheap`, `mid`, `frontier` become `haiku`, `sonnet`, `opus` |
| `codex` | `architecture-audit` in the `skills` folder under `~/.agents` | kept as written |

`--project-dir DIR` installs into the same folders under `DIR` instead of the
home directory, and `--dest DIR` into an explicit directory.
`--dry-run` reports what would change.

The installer copies `SKILL.md`, `agents/`, `assets/` and `references/`; the
skill's own tests and the IDE workflow file stay in the repository. It writes
`.architecture-audit-manifest.json` next to them:

```json
{"version": 1, "files": {"SKILL.md": "<sha256>", "agents/orchestrator.md": "<sha256>"}}
```

The manifest marks the directory as owned by this installer. An update or an
uninstall goes ahead only when every listed file still has its hash and nothing
unlisted is present, so a directory the installer did not write, or a copy
edited by hand, is never overwritten.

```bash
python3 scripts/install.py verify --provider claude
```

`verify` exits 0 when the copy is intact and matches this checkout, 1 when it
is intact but from another version or for the other provider, 3 when it is not
an intact owned copy (a link, a missing, changed or extra file, or a directory
it cannot read), and 4 on any other file system error. `uninstall` removes an
intact owned copy, and `manifest --provider claude` prints the manifest this
checkout would install. After `git pull`, run `install` again to update.

An update writes the new copy next to the old one, swaps them with two renames
and then deletes the old copy. On macOS and Linux a lock file beside the
destination (`.architecture-audit.lock`) makes a second install or uninstall of
the same folder stop with exit 3 while one runs; on Windows, run one at a time.
If the process dies between the renames, the old copy stays as
`architecture-audit.previous` beside the destination and the next install
stops until you look at it: rename it back if the destination is missing,
otherwise delete it. A half-written `.architecture-audit.staging-*` folder that
a killed install of the same destination left is removed by the next install;
any other folder is left alone.

## Usage

In a session in the repository to audit, ask for it, for example "run an
architecture audit", or invoke `/architecture-audit` where the agent supports
slash commands. In Claude Code the skill dispatches its own subagents in four
waves: graph analysis, composition, control, then scoring and the report.

On request (`/architecture-audit upload`) the skill can also upload the report
to a Google Drive folder through a Drive connector; see
`references/drive-upload.md`. Without that request it uploads nothing.

## Differences from upstream

The skill matches Somnio AI Tools `main` plus these open upstream pull
requests, merged together:

- [#83](https://github.com/somnio-software/somnio-ai-tools/pull/83) clarify the report's project name and history
- [#84](https://github.com/somnio-software/somnio-ai-tools/pull/84) close scoring gaps in cap, ratchet and containment
- [#89](https://github.com/somnio-software/somnio-ai-tools/pull/89) count composition-root placement and wiring files the same way in every run
- [#90](https://github.com/somnio-software/somnio-ai-tools/pull/90) judge the audit on code only, not on teams or ownership
- [#95](https://github.com/somnio-software/somnio-ai-tools/pull/95) put cycles and direction first

As each one merges upstream, `sync-upstream pull` brings it back here with
nothing left over, and the list shrinks. Around the skill, this repository
adds the standalone installer, the sync script, and a Python test for the
metrics-script contract that upstream checks in its Dart CLI suite.

## Syncing with upstream

`upstream.json` records the upstream repository, branch, the skill's path
(the same in both repositories) and `synced_commit`, the upstream commit last
pulled. `scripts/sync-upstream` is the only way upstream changes come in.

```bash
git remote add upstream https://github.com/somnio-software/somnio-ai-tools.git
```

Without that remote the script fetches the URL in `upstream.json`; `--source`
takes another remote, URL or local checkout, and `--ref` another branch.

**Status.** Changes nothing; shows both directions:

```bash
scripts/sync-upstream status
```

It lists the upstream changes to the skill since `synced_commit`, says whether
they would apply cleanly, and lists the local-only changes (`HEAD` against
`synced_commit`), which are what upstream does not have yet.

**Upstream to here.** Applies the upstream changes since `synced_commit` with a
three-way merge and advances `synced_commit`:

```bash
scripts/sync-upstream pull
```

The skill directory and `upstream.json` must have no uncommitted or untracked
changes. A clean result is staged for review with `git diff --cached`; on a
conflict (exit 1) the files carry conflict markers to resolve before
committing. Run the tests and commit. When the changes cannot be applied at
all, for example upstream deleted a file edited here or an ignored file is in
the way, `pull` exits 2 and changes nothing, `synced_commit` included; it
prints the `git diff` that shows the upstream changes so you can apply them by
hand and then set `synced_commit` yourself.

**Here to upstream.** Writes the local-only changes as a patch that applies at
the root of a Somnio AI Tools checkout:

```bash
scripts/sync-upstream outgoing --output architecture-audit.patch
```

In a Somnio AI Tools checkout, on a new branch from `main`, apply it with
`git apply --3way architecture-audit.patch`, split it into commits that follow
that repository's contribution guide, and open the pull request there. If
upstream changed the skill since `synced_commit`, the script says so; run
`pull` first so the patch is made against current upstream.

## Development

```bash
python3 -m pip install -r requirements-dev.txt
```

```bash
python3 -m pytest
```

```bash
ruff check scripts/install.py scripts/sync-upstream tests && ruff format --check scripts/install.py scripts/sync-upstream tests && mypy
```

The tests cover the skill's metrics script (`skills/architecture-audit/tests`),
the metrics-script contract, the installer and the sync script; CI runs them in
random order. Change the skill itself upstream first where you can: the files
under `skills/architecture-audit/` mirror upstream, and lint does not touch them.

## License

MIT; see [LICENSE](LICENSE) and [NOTICE](NOTICE).
