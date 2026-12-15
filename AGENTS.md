# Notes for AI Agents

## Git workflow

- Write commit messages as `type: summary` (Conventional Commits, enforced by
  `.config/committed.toml`), with the subject at most 72 characters. Add a short body only
  when it explains rationale the diff doesn't show.
- Never push a git tag to this repo without the user's approval for that specific tag, and
  never push one shaped like a version number (such as `v99.0.0`), even as a testing
  workaround. Projects that copy from this repo can see its tags, and a stray one could resolve
  as a real release. A local testing tag that isn't version-shaped needs no approval; delete
  it as soon as the test is done.

## Render-validation test suite

The suite lives in `template/{% if is_template %}tests{% endif %}/`. Run it with:

```sh
mise x -- pytest "template/{% if is_template %}tests{% endif %}/"
```

- `conftest.py`: shared fixtures.
- `test_render.py`: renders every `ANSWER_MATRIX` entry in `answer_matrix.py` and checks the
  output, including an update from the last tag and a copy from a Template child.
- `test_content.py`: config and content consistency, such as nav completeness and hook-tool
  availability.
- `test_validators.py`: checks that `copier.yml.jinja`'s `validator:` blocks reject each
  `INVALID_ANSWER_MATRIX` entry.
- `test_answer_matrix_coverage.py`: audits `answer_matrix.py` against the real question set.

`docs/maintaining/render-tests.md` lists each test and what it checks. **Update it whenever you
add, remove, or change a test.**

Keep `answer_matrix.py` in step with `copier.yml.jinja` in the same change:

- **New question or new choice value:** use every value in at least one
  `ANSWER_MATRIX` entry, respecting the question's `when:` and any `validator:`.
  Prefer changing an existing entry over adding one, since each entry costs a
  full render. `test_answer_matrix_coverage.py` catches a missing `choices:`
  value, but not a missing yes/no value, so cover both of those by hand.
- **A value the last release doesn't accept** (new or renamed): the
  update-path test copies each entry at that release first, so give the entry
  `"_old_tag_overrides": {"<question>": "<value that release accepts>"}` until
  the next release ships, then remove it.
- **New `validator:` constraint:** add a combination it should reject to
  `INVALID_ANSWER_MATRIX`, with an `expected_error` substring of its message.
- **Renamed or removed question or value:** update every entry that uses it.

The suite has a second copy in root `tests/`, which PR Validation runs; descendant templates
inherit the `template/` copy. Add each new or changed test to both, unless descendants
shouldn't inherit it; then add it to root `tests/` only. Run each copy before committing: the
`template/` copy with the command above, and root's with `mise x -- pytest tests/`.

A hook's tool entry in `mise.toml.jinja` and its gate in `prek.toml.jinja` must use the same
condition. `test_hook_tools_available` checks that every local prek hook's tool is installed
for each answer combination, and relies on that match. `jactionlint` needs
`covers_github`, not `using_github`: `copy-template-files` copies all of `template/`,
workflows included, into every Template project, so an Azure DevOps Template project still
runs jactionlint. Gate other platform content on `covers_github` or `covers_azdo` for the same
reason.

## Content for the first copy only

Copier sets `_copier_operation` for tasks and `_exclude` only, not when it renders file
contents. To write something into a file on the first `copier copy` only, gate it on
`not project_initialized`: the answers file records `project_initialized: true`, so it's unset
on a first copy and set on both sides of every `copier update`. Existing projects then never
receive the content, and an update has no diff to conflict with.

## Setup checklist

`setup_checklist` in `copier.yml.jinja` lists what a new project's owner has to finish by hand;
`copier copy` opens it as a GitHub Issue or prints it. **Add to it whenever a new feature needs
the user to configure, replace, or complete something after copying.**

## Integration test runbooks

The `runbook-*.md` pages in `docs/maintaining/integration-testing/` list only what a person
does in an integration test run: setup, starting the run, the checks that need judgment,
updating Repo B, and cleanup. Each is static and unconditional, since a template author tests
every feature on both platforms, and each step is exact, the same on every run.
`automated-checks.md` beside them lists every check the scripts run, one line each, with the
function that runs it. **When a script gains, drops, or changes a check, update
`automated-checks.md` in the same change. Add a runbook step only for what a script can't
check.**

`runbook-key-vault.md` tests an external secret store on demand, not every release, and records
each run. **When a change touches the Key Vault wiring (the `key-vault-*` actions and pipeline
templates, or a workflow's or pipeline's Key Vault steps) or bumps `azure/login` or the
`AzureKeyVault` task a major version, say that the Key Vault test needs a run.**
Record each run as a row in root `docs/`'s Test Records table only; `template/`'s copy of the
table stays empty, so descendants don't inherit this project's runs. `copier update` keeps the
root rows (see [Managed files](#managed-files)).

## Renovate `schedule` cron syntax is not standard cron

Renovate's `schedule` option (in `renovate.json` and `template/renovate.json.jinja`)
looks like 5-field cron, but Renovate reads it differently on every platform:

- The minutes field **must** be `*`. Renovate has no minute-level granularity, and a schedule
  that restricts minutes is invalid.
- A schedule defines an allowed **time window**, not a trigger time. Renovate runs on its own
  polling cadence, outside this project, and acts only inside the window. The Mend-hosted app
  runs every few hours, so it can skip a one-hour window entirely; keep the window a full day.

So `"* * 1 * *"` is the correct form for "once a month, on the 1st". Don't change it to
`"0 0 1 * *"`: that restricts the minutes field, which Renovate rejects.

Reference: <https://docs.renovatebot.com/key-concepts/scheduling/>

## Tooling

`mise.toml` pins every dev tool; run them as `mise x -- <tool>`, not from `PATH`. prek's Git
hooks (`.config/prek.toml`) run the linters and formatters on every commit and check the commit
message. Fix what they report instead of bypassing them with `--no-verify`.

## Managed files

Tooling writes these; don't edit them by hand:

- `.config/copier-answers.yml`: Copier's record of this project's answers.
- `CHANGELOG.md` and `.config/knope-current-version.json`: Knope updates both when it prepares
  a release.
- The README's lifecycle notice: set by the `lifecycle` answer; change it with
  `mise run set-lifecycle`.
- `docs-site/` (when docs are built into the repo): CI rebuilds
  it from `docs/` whenever docs change on `main`.

Files from the parent template change through `mise run copier-update`, which never overwrites
a local edit. It diffs renders of the old and new template versions and merges that diff three
ways with this project's local changes. A local edit survives every update; only a parent
change to the same or adjacent lines touches it, and that surfaces as a conflict to resolve,
not a silent loss. Check Copier's docs before asserting how an update treats a file; don't
reason from memory.

## Documentation

Docs live in `docs/` and are built with Zensical. Add every new page to `nav` in
`zensical.toml`.
