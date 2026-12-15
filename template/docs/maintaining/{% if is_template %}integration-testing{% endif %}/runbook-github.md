# Integration Test Runbook (GitHub)

What you do in a GitHub integration test run, from setup to cleanup, as the last step before a
release. The run checks everything else on its own; see [Automated Checks](automated-checks.md).

Each command block's title says where to run it: this template's clone, or Repo A's or Repo B's
clone, at the **Local clone** path in that repo's entry in the run's summary. Each entry's
**Web** link opens that repo on GitHub.

!!! bug "Checkbox state isn't saved"
    You can tick the boxes as you go, but reloading or leaving the page clears them. Finish the
    list in one sitting.

## Before You Start

- [ ] The GitHub [Prerequisites](../../getting-started/prerequisites.md) are in place for the
  account that will own the test repos, which is this repo's owner unless you pass `--owner`
  below: all four GitHub apps, including the optional ones, each with access to all
  repositories, since the test repos are public with `code_coverage` on; and the GitHub CLI,
  logged in, with Git authentication set up.
- [ ] Give the GitHub CLI the scopes the run and its cleanup need:

    ```sh title="In any directory"
    gh auth refresh -h github.com -s repo,workflow,delete_repo
    ```

- [ ] Set the `CODECOV_TOKEN` environment variable to that account's global Codecov upload
  token, which the run stores as Repo A's secret; a new repo has no per-repo token yet. The
  run requires it, and stops before creating anything without it.

## Running the Test

- [ ] Start the run:

    ```sh title="In this template's clone"
    mise run integration-test-gh
    ```

    To create the repos under another user or organization you can create repos in, add
    `--owner <user-or-org>`.

- [ ] When it finishes, its summary says "all checks passed" for both repos. If a check failed,
  see [When a Check Fails](index.md#when-a-check-fails).

## Checking by Hand

- [ ] Each item in Repo A's **Template Setup Checklist** issue applies to a GitHub project.
- [ ] Repo A's **Settings > GitHub Apps** lists Renovate.

## Updating Repo B

Repo B is a copy at the last stable release. Update it the way a user would, then verify the
update.

- [ ] Update on a branch to this template's `HEAD`, the release candidate, pressing Enter at
  each prompt to accept the default:

    ```sh title="In Repo B's clone"
    git switch main
    git pull
    git switch -C integration-test/copier-update
    mise x -- uvx --refresh --from copier@latest --with jinja2-shell-extension copier update --answers-file .config/copier-answers.yml --skip-answered --trust --vcs-ref=HEAD
    ```

    This is the [upgrade guide](../upgrading-from-0x.md)'s command, not Repo B's
    `copier-update` task: Repo B starts at a 0.x release, whose task runs a Copier older than
    this template's `_min_copier_version`.

- [ ] The update finishes without an error or the warning "mise couldn't update its
  lockfiles", and its lockfiles match the pins it wrote:

    ```sh title="In Repo B's clone"
    MISE_ENV=ci mise lock --check
    ```

- [ ] Install the updated tools, so their installs update the lockfiles now, not in the commit
  hooks, which would stop the commit:

    ```sh title="In Repo B's clone"
    mise install
    ```

- [ ] Commit the update and open its PR. Each command runs only if the one before it succeeded:

    ```sh title="In Repo B's clone"
    git add -A &&
    git commit -m "chore: copier update" &&
    git push -u origin integration-test/copier-update &&
    gh pr create --title "chore: copier update" --body "Integration test." &&
    gh pr merge --squash --auto --delete-branch
    ```

- [ ] Once the update's PR merges, apply its `.github/settings.yml` with gh-settings, as the
  [upgrade guide](../upgrading-from-0x.md) has a 0.x project do, and answer yes when it asks:

    ```sh title="In Repo B's clone"
    git switch main
    git pull
    mise run sync-repo-settings
    ```

    A Repo B copied at a release before gh-settings has none of its settings applied until now,
    so the run shows its settings checks as `[SKIP]`.

- [ ] Verify the update:

    ```sh title="In this template's clone"
    mise run integration-test-verify-update-gh
    ```

    It finds the newest run's Repo B from its local clone, and every check prints `[PASS]`. See
    [Automated Checks](automated-checks.md#github) for what it checks.

## Cleaning Up

- [ ] Delete the test repos, and confirm when it asks:

    ```sh title="In this template's clone"
    mise run integration-test-cleanup-gh
    ```

    It deletes every integration-test repo under this repo's owner, and their local clones,
    including any left by a run that stopped partway. If the run used `--owner`, add the same
    `--owner <user-or-org>` here.
