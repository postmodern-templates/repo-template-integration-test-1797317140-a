# Automated Checks

Every check the integration test scripts run, and the function that runs it. A run prints each
one as `[PASS]` or `[FAIL]`, and a failure doesn't stop the run, so one run reports them all.
The [runbooks](index.md#runbooks) hold only what's left for you to do.

## Test Repos

Each per-release run creates two repos per platform:

- **Repo A**, a copy at `HEAD` with `code_coverage` on and, on GitHub, `zensical_target:
  GitHub Pages`. Every check below runs against it.
- **Repo B**, a copy at the last stable release with `code_coverage` off and, on GitHub,
  `zensical_target: docs-site Directory in Repo`. You update it by hand; the verify task then
  checks the update.

Before its checks, the run merges a setup PR into each repo (`prepare_repo_a()` and
`prepare_repo_b()` in `scripts/repo_edits.py`), so the checks don't depend on timing:

- Repo A pins an old typos, an old `jinja2-shell-extension`, a vulnerable `jinja2==2.11.2`,
  and an abandoned `pytest-runner`, and lifts Renovate's schedule for them alone, so Renovate
  has PRs to open on any day. It commits a minimal `coverage.xml`, for PR Validation's coverage
  step, then relocks mise.
- Both repos skip links into this template's published docs, whose new pages exist only once
  the release publishes them.
- Repo B gets a branch, `integration-test/older-recorded-version`, whose answers record the
  commit just before the newest release, so the update check finds a newer release there.

A test repo's deliberately bad commits, such as a bad PR title or a broken link, skip its local
prek hooks, so they reach the server-side check they test.

## GitHub

In `scripts/integration_test_github.py`.

| Check | Function |
| --- | --- |
| Repo A is public, and GitHub Pages deploys from a workflow with no branch restriction | `verify()` |
| `.github/settings.yml`'s description, homepage, merge, label, ruleset, workflow, environment, and Dependabot settings are applied | `report_settings_checks()` |
| A bad PR title fails PR Validation, and branch protection blocks merging it | `check_bad_title_blocks_merge()` |
| A failing test fails PR Validation, and branch protection blocks merging it | `check_failing_tests_block_merge()` |
| PR Validation uploads `coverage.xml`, Codecov accepts it, and Codecov shows a report for the setup branch | `check_coverage_upload()` |
| Every link in the setup checklist issue opens, and every image README.md embeds loads | `check_setup_links_and_images()` |
| Copier Update Check reports no update on Repo A | `check_copier_update_check()` |
| A `copier update` to the commit Repo A was copied at changes nothing | `check_noop_update()` |
| A docs-only merge releases nothing; a `feat:` merge opens a release PR; merging it creates a tag, a GitHub Release, and a Pages deploy of `latest` | `check_release_flow()` |
| A docs merge deploys the site; its `dev` version shows the change, `latest` is the newest release, and the site root serves `latest` | `check_docs_publish()` |
| Repo Health Check passes | `check_repo_health_check()` |
| Abandoned Dependencies opens an issue for `pytest-runner`'s archived repository | `check_abandoned_dependencies()` |
| On a branch with a broken link, Repo Health Check fails and names the link | `check_broken_link_fails()` |
| Prerelease runs tag `alpha` and `beta`, and the same label twice at one commit is blocked | `check_prerelease_flow()` |
| Renovate opens a pinned Dependency Dashboard listing `pytest-runner` as abandoned, PRs bumping typos and `jinja2-shell-extension`, and a `[security]` PR for jinja2 | `check_renovate_app()` |
| On Renovate's typos PR, PR Validation passes, runs prek on every file, and skips the PR title check | `check_renovate_app()` |
| On Renovate's PRs, the relock workflow runs and commits a relock where Renovate left mise.lock stale, and PR Validation passes, installs mise `--locked`, and reports the required `tests` check | `check_renovate_pr()` |
| The author is credited in `.all-contributorsrc` and README.md, and the All Contributors bot opens a PR for a comment | `check_all_contributors()` |
| On Repo B, Copier Update Check reports no update on `main`, detects the newest release on the older-version branch, and sends its notification | `check_copier_update_check()` |
| After you update Repo B: the update commit is on `main`, no conflict markers remain, `.github/settings.yml` is applied, and PR Validation passes on a new PR | `check_post_update()`, `report_settings_checks()` |

## Azure DevOps

In `scripts/integration_test_azdo.py`.

| Check | Function |
| --- | --- |
| Every expected pipeline is registered | `verify()` |
| A blocking build-validation policy on `main` runs PR Validation | `report_pr_validation_policy()` |
| Project Administrators can bypass the policy | `report_bypass_permission()` |
| PR Validation on Repo A's setup PR publishes code coverage | `check_code_coverage()` |
| Every link in the setup checklist opens, and every image README.md embeds loads | `check_setup_links_and_images()` |
| Copier Update Check reports no update on Repo A | `check_copier_update_check()` |
| A `copier update` to the commit Repo A was copied at changes nothing | `check_noop_update()` |
| Repo Health Check passes | `check_repo_health_check()` |
| On a branch with a broken link, Repo Health Check fails and names the link; a push to that branch's open PR starts PR Validation again | `check_broken_link_fails()` |
| A bad PR title fails PR Validation | `check_bad_title_blocks_merge()` |
| A failing test fails PR Validation and blocks completing the PR | `check_failing_tests_block_merge()` |
| A docs-only merge releases nothing; a `feat:` merge opens a release PR whose validation passes; completing it creates a tag | `check_release_flow()` |
| A `fix:` merge right after the release publishes nothing; prerelease runs tag `alpha` and `beta`, and the same label twice at one commit is blocked | `check_prerelease_flow()` |
| A docs merge's Zensical Build & Commit run commits the built site, and `docs-site/index.html` on `main` shows the change | `check_docs_site_commit()` |
| The Renovate job succeeds, reports `pytest-runner` as abandoned, and opens PRs bumping typos and `jinja2-shell-extension`, and a `[security]` PR for jinja2 | `check_renovate()` |
| On Renovate's typos PR, PR Validation passes, runs prek on every file, and skips the PR title check | `check_renovate_pr_validation()` |
| On Renovate's `jinja2-shell-extension` PR, PR Validation passes and installs mise `--locked` | `check_renovate_pr_relocked()` |
| On Repo B, Copier Update Check reports no update on `main` and detects the newest release on the older-version branch | `check_copier_update_check()` |
| After you update Repo B: the update commit is on `main`, no conflict markers remain, each pipeline is registered only under its current name, and PR Validation passes on a new PR | `check_post_update()` |

## Azure Key Vault

In `scripts/integration_test_key_vault.py`. Each run creates one Standard repo that reads its
CI secrets from a vault, under names that start with the repo's.

| Check | Function |
| --- | --- |
| GitHub: PR Validation reads `CODECOV_TOKEN` through a federated credential for pull requests, and Copier Update Check reads `APPRISE_URL` through one for `main` | `run_github()` |
| Azure DevOps: PR Validation, and Monthly Maintenance's Copier Update Check, Renovate, and Repo Health Check jobs, each read their secrets through a workload identity service connection and succeed | `run_azdo()` |
