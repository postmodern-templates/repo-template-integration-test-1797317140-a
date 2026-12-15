# Platform Secrets

With `secrets_store: Platform Secrets`, CI reads its secrets from GitHub Actions
secrets or Azure Pipelines secret variables.
[Secrets and Tokens](../reference/token-permissions.md#secrets) says how to get each value.

## Set Them with mise

Once you have each value, run `mise run provision-secrets`. It prompts for each one through
the platform's CLI (`gh secret set` / `az pipelines variable create`), masked as you type and
never passed as a command-line argument. Rerun it any time, for example to rotate a value.

## Set Them by Hand

=== "GitHub"

    Add each secret to the repo:

    === "Web"

        Under the repo's **Settings > Secrets and variables > Actions**, choose **New
        repository secret**, enter the name and value, and choose **Add secret**.

    === "CLI"

        In the repo, run this once per secret; it prompts for the value:

        ```sh
        gh secret set APPRISE_URL
        ```

=== "Azure DevOps"

    Each pipeline holds its own variables, so add each secret to every pipeline that reads
    it:

    | Pipeline | Secrets |
    | --- | --- |
    | Maint (Auto) - Monthly Maintenance | `APPRISE_URL`, `GITHUB_COM_TOKEN` |
    | Docs (Auto) - Zensical Build & Commit (not with `zensical_target: None`) | `APPRISE_URL`, `GITHUB_COM_TOKEN` |
    | Release (Auto) - Prepare & Publish Release (with `releases`) | `GITHUB_COM_TOKEN` |
    | Test (Auto) - PR Validation | `GITHUB_COM_TOKEN` |

    === "Web"

        Open the pipeline, choose **Edit > Variables**, then **New variable**. Enter the
        name and value, select **Keep this value secret**, choose **OK**, then **Save**.

    === "CLI"

        Run this once per pipeline and secret, replacing `<repo>` and `<pipeline>`; it
        prompts for the value:

        ```sh
        az pipelines variable create --name GITHUB_COM_TOKEN --pipeline-name "[<repo>] <pipeline>" --secret true
        ```
