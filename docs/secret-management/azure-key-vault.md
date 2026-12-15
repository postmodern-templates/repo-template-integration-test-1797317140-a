# Azure Key Vault

With `secrets_store: Azure Key Vault`, CI reads its secrets from
an Azure Key Vault. Set up CI's access to it once per repo, before the first run, then fill
in the settings file
(`.github/actions/key-vault-settings/action.yml` on GitHub,
`.azurepipelines/templates/key-vault-settings.yml` on Azure DevOps): the vault's name,
the IDs or service connection below, and each secret's name in the vault. A secret's vault
name defaults to its CI name with hyphens for underscores (`APPRISE_URL` reads
`APPRISE-URL`); change its entry when your vault uses another name.

!!! info "Check the vault's permission model first"

    A vault grants access through either **Azure RBAC** (role assignments) or **access
    policies**, and the grant step below differs for each. Find yours on the vault's
    **Settings > Access configuration** page.

    Choosing a permission model's tab in any step below switches every step on the page.
    Granting access takes **Owner** or **User Access Administrator** on an Azure RBAC vault,
    and **Contributor** or **Key Vault Contributor** on an access-policy vault.

## Give CI Access

=== "GitHub"

    Workflows sign in as a Microsoft Entra app registration, through federated credentials:
    one for the repo's `main` branch, which Monthly Maintenance runs on, and, with
    `code_coverage`, one for pull requests, where PR Validation reads
    `CODECOV_TOKEN`. Each credential's subject has to match the workflow token's,
    which starts with `repo:<owner>/<repo>` unless your organization customizes its OIDC
    subject claim; if it does, follow that format instead.

    1. In the Azure portal, under **Microsoft Entra ID > App registrations**, choose **New
       registration**, name it after the repo, and register it. Note its **Application
       (client) ID** and **Directory (tenant) ID**.
    1. In the app's **Certificates & secrets > Federated credentials**, choose **Add
       credential**, then **Other issuer**. Set **Issuer** to
       `https://token.actions.githubusercontent.com`, **Subject identifier** to
       `repo:<owner>/<repo>:ref:refs/heads/main`, and **Name** to `github-main`.
    1. Add a second credential the same way, with the subject
       `repo:<owner>/<repo>:pull_request`, named `github-pull-request`.

    Grant the app read access to the vault's secrets:

    === "Azure RBAC"

        On the vault, under **Access control (IAM)**, choose **Add > Add role assignment**.
        Pick **Key Vault Secrets User**, then under **Members** select the app, and choose
        **Review + assign**.

        To limit this repo to its own secrets in a shared vault, assign the role on each
        secret instead: see [Limit a Repo to Its Own Secrets](#limit-a-repo-to-its-own-secrets).

    === "Access policies"

        On the vault, under **Access policies**, choose **Create**. Under **Secret
        permissions**, select **Get**. On the **Principal** page, select the app, then choose
        **Next** until **Create**.

    Last, in `.github/actions/key-vault-settings/action.yml`, set the `client-id` and
    `tenant-id` outputs to the IDs from the first step. Neither is a secret: the federated
    credentials, not the IDs, decide which workflows can sign in.

=== "Azure DevOps"

    Pipelines sign in through an Azure Resource Manager service connection that uses
    workload identity federation, so no secret is stored.

    1. Under **Project settings > Service connections**, choose **New service connection >
       Azure Resource Manager**, then **Workload identity federation (automatic)**. Pick the
       vault's subscription, and name the connection.
    1. Set `KEY_VAULT_SERVICE_CONNECTION` in
       `.azurepipelines/templates/key-vault-settings.yml` to that name.
    1. Open the connection's **Manage App registration** link, and note the app's name.

    Grant that app read access to the vault's secrets:

    === "Azure RBAC"

        On the vault, under **Access control (IAM)**, choose **Add > Add role assignment**.
        Pick **Key Vault Secrets User**, then under **Members** select the app, and choose
        **Review + assign**.

        To limit this repo to its own secrets in a shared vault, assign the role on each
        secret instead: see [Limit a Repo to Its Own Secrets](#limit-a-repo-to-its-own-secrets).

    === "Access policies"

        On the vault, under **Access policies**, choose **Create**. Under **Secret
        permissions**, select **Get** and **List**, which the `AzureKeyVault@2` task asks for.
        On the **Principal** page, select the app, then choose **Next** until **Create**.

    Last, under the connection's **Security > Pipeline permissions**, add each pipeline, or
    permit the connection when each pipeline's first run asks.

## Limit a Repo to Its Own Secrets

In a vault that several repos share, each repo's identity can read every secret unless its
access is scoped per secret. Give each repo's secrets their own names, such as
`<repo>-APPRISE-URL`, and set those names in the settings file.

=== "Azure RBAC"

    Assign **Key Vault Secrets User** on each of the repo's secrets instead of on the vault;
    CI reads secrets by name, so it needs no access to the vault itself. For each secret, open
    it under the vault's **Objects > Secrets**, then under **Access control (IAM)**, choose
    **Add > Add role assignment**. Pick **Key Vault Secrets User**, select the app (on
    Azure DevOps, the service connection's app), and choose **Review + assign**.

    To share one secret across repos, such as a single `APPRISE-URL`, assign the role on that
    secret to each repo's identity.

=== "Access policies"

    An access policy covers every secret in the vault, so it can't limit a repo to some of
    them. Either give each repo its own vault (or each group of repos that may read each
    other's secrets), or move the vault to Azure RBAC under **Settings > Access
    configuration**. Access policies stop applying once the vault switches, so assign every
    identity that uses the vault its roles before switching.
