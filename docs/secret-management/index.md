# Secret Management

CI never keeps credentials in the repo: it reads them at run time from a secret store. This
project's CI reads the secrets below;
[Secrets and Tokens](../reference/token-permissions.md#secrets) says what each one is for and
how to get its value.

| Secret | Read by |
| --- | --- |
| `APPRISE_URL` | Monthly Maintenance, to notify when a template update is available; on Azure DevOps, also its Renovate job and the docs pipeline |
| `GITHUB_COM_TOKEN` | (Azure DevOps only) Every pipeline, for github.com downloads and lookups |
| `CODECOV_TOKEN` | (GitHub with `code_coverage` only) PR Validation, to upload coverage |

## Where CI Reads Them

The [`secrets_store`](../reference/template-questions.md#secrets_store-platform-secrets-azure-key-vault)
answer picks where CI reads its secrets:

- [Platform Secrets](platform-secrets.md) (the default): GitHub Actions secrets or Azure
  Pipelines secret variables, which `mise run provision-secrets` sets.
- [Azure Key Vault](azure-key-vault.md): a vault CI reads at run time through a federated
  identity, so neither platform stores an Azure credential.
