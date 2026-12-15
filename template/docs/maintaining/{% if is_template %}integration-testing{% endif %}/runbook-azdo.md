# Integration Test Runbook (Azure DevOps)

What you do in an Azure DevOps integration test run, from setup to cleanup, as the last step
before a release. The run checks everything else on its own; see
[Automated Checks](automated-checks.md).

Each command block's title says where to run it: this template's clone, or Repo A's or Repo B's
clone, at the **Local clone** path in that repo's entry in the run's summary. Each entry's
**Web** link opens that repo in Azure DevOps. `<org>` and `<project>` are the Azure DevOps
organization and project the test repos go in.

!!! bug "Checkbox state isn't saved"
    You can tick the boxes as you go, but reloading or leaving the page clears them. Finish the
    list in one sitting.

## Before You Start

- [ ] The Azure DevOps [Prerequisites](../../getting-started/prerequisites.md) are in place for
  `<project>`: the project settings, the build service permissions, and the Azure CLI with its
  Azure DevOps extension, logged in, and Git signed in to `<org>`.
- [ ] A GitHub token is available: log in with `gh auth login`, or set the `GITHUB_COM_TOKEN`
  environment variable to a GitHub token with no scopes. The run sets it on every pipeline, for
  mise's tool downloads and Renovate's lookups on github.com, and stops before creating anything
  without one.
- [ ] `<org>` and `<project>` are set for the integration-test tasks, once per machine, in
  `mise.local.toml` in this template's clone, which git ignores:

    ```toml title="mise.local.toml"
    [env]
    INTEGRATION_TEST_AZDO_ORG = "<org>"
    INTEGRATION_TEST_AZDO_PROJECT = "<project>"
    ```

    A template hosted on Azure DevOps defaults to its own org and project, so it needs this only
    to test somewhere else. Passing `--org` and `--project` to a task overrides either.

## Running the Test

- [ ] Start the run:

    ```sh title="In this template's clone"
    mise run integration-test-azdo
    ```

- [ ] When it finishes, its summary says "all checks passed" for both repos. If a check failed,
  see [When a Check Fails](index.md#when-a-check-fails).

## Checking by Hand

- [ ] Each item in Repo A's setup checklist, repeated under Repo A in the run's summary, applies
  to an Azure DevOps project.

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
    az repos pr create --source-branch integration-test/copier-update --target-branch main --title "chore: copier update" --merge-commit-message "chore: copier update" --auto-complete true --squash true --delete-source-branch true
    ```

    Without `--merge-commit-message`, Azure DevOps squash-merges with a generic "Merge pull
    request N" message instead of the PR title.

- [ ] Once the update's PR completes, repoint or delete any pipeline registrations it renamed
  or merged:

    ```sh title="In Repo B's clone"
    git switch main
    git pull
    mise run migrate-azdo-pipeline-names
    ```

- [ ] Verify the update:

    ```sh title="In this template's clone"
    mise run integration-test-verify-update-azdo
    ```

    It finds the newest run's Repo B, with its org and project, from its local clone, and every
    check prints `[PASS]`. See [Automated Checks](automated-checks.md#azure-devops) for what it
    checks.

## Cleaning Up

- [ ] Delete the test repos and their pipelines, and confirm when it asks:

    ```sh title="In this template's clone"
    mise run integration-test-cleanup-azdo
    ```

    It deletes every integration-test repo and pipeline in the project, and their local clones,
    including any left by a run that stopped partway.
