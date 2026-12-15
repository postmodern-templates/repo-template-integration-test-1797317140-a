# Troubleshooting

## Setup

**mise says the config isn't trusted.** mise won't read a `mise.toml` it hasn't been told to
trust. Run `mise trust` from the repo root, then `mise install`.

**Copier stops at the Repo Setup Actions question.** That question's validator checks the
platform CLI before anything runs, and its message says what's missing: install `gh` or `az`,
run `gh auth login` or `az login`, or add the Azure DevOps extension with
`az extension add --name azure-devops`. See
[Prerequisites](../getting-started/prerequisites.md). Choosing `None` skips the check, and the
setup it guards.

**Copier says the destination repository is dirty.** Copier won't copy over or update
uncommitted changes. Commit or stash them, then run it again.

## Releases

**No release PR opens.** In order of likelihood:

- Nothing since the last release bumps the version: `docs:` commits don't, and neither do
  `chore:` commits other than Renovate's. That's expected; see
  [Releasing](releasing.md).
- On GitHub, Actions isn't allowed to open pull requests. Enable **Allow GitHub
  Actions to create and approve pull requests**; see
  [Manual Repo Settings](../reference/manual-repo-settings.md).
- On Azure DevOps, the build service identity can't push branches or open pull
  requests. Grant it the repository permissions in
  [Prerequisites](../getting-started/prerequisites.md).

**The release PR can't merge because its check never runs.** On GitHub, each
push a bot makes to the release PR waits for someone to click **Approve and run workflow**; see
[Releasing](releasing.md).

## Dependencies

**Renovate doesn't update a dependency.** Renovate skips a release until it's 7 days old
(`minimumReleaseAge` in `renovate.json`), so a newer one waits for a later monthly window;
vulnerability fixes don't wait. Otherwise, run `mise run renovate-lookup` and check whether the
dependency appears, with the right version, in the `packageFiles with updates` log entry. If it
doesn't, Renovate can't see it; see
[Adding a Dependency or Tool](development.md#adding-a-dependency-or-tool). If it does, on GitHub check
that the Renovate app has access to this repo.

**CI fails with `<tool>@<version> is not in the lockfile`.** A pin in `mise.toml` or
`mise.ci.toml` changed without its lockfile, and CI installs with `--locked`. Run
`mise run lock`, then commit `mise.lock`, `mise.ci.lock`, and `.mise/locks/`.

**`mise install` changes `mise.lock`.** Installing an npm tool, such as Renovate, adds a
`provenance` table to its entry, which `mise lock` doesn't write. The change is expected; commit
it.

## Template updates

**`copier update` fails while rendering your project's old version.** See
[Updating from the Parent Template](updating-from-template.md#troubleshooting).

**`copier update` says mise couldn't update its lockfiles.** The update locks every mise tool
after it merges, which fails while `mise.toml` or `mise.ci.toml` has a conflict, or without
mise installed. Resolve any conflict, then run `mise run lock` and commit the lockfiles with
the update.
