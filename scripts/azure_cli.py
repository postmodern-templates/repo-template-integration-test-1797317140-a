"""Azure CLI helpers for integration tests that create Azure resources.

They sign test repos in to Azure through federated identity: a Microsoft Entra app
registration with federated credentials on GitHub, or a workload identity service
connection on Azure DevOps.
"""

import json
import time
from pathlib import Path

import integration_test_github as github
from console import run

GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com"


def az_value(*args: str) -> str:
    """Run `az <args>` and return its trimmed stdout.

    Returns:
        The command's stdout, stripped of surrounding whitespace.

    """
    return run("az", *args, capture=True).stdout.strip()


def az_json(*args: str) -> object:
    """Run `az <args> -o json` and parse its output.

    Returns:
        The parsed JSON.

    """
    return json.loads(az_value(*args, "-o", "json") or "null")


def json_file(directory: str, name: str, content: object) -> str:
    """Write `content` to a JSON file, for an az argument that takes `@<file>`.

    On Windows, az is a batch wrapper, and cmd.exe mangles the quotes in a JSON
    argument; a file sidesteps that.

    Returns:
        The file's path.

    """
    path = Path(directory, name)
    path.write_text(json.dumps(content), encoding="utf-8")
    return str(path)


def check_azure(subscription: str, resource_group: str | None) -> str:
    """Verify az is signed in, and can see the resource group if there is one.

    Returns:
        The subscription's tenant ID.

    Raises:
        SystemExit: if az isn't signed in or can't see the resource group.

    """
    account = run(
        "az", "account", "show", "--subscription", subscription,
        "--query", "tenantId", "-o", "tsv",
        check=False, capture=True,
    )  # fmt: skip
    if account.returncode:
        raise SystemExit(
            f"az can't see subscription {subscription!r}. Sign in with `az login`, "
            "then rerun."
        )
    if not resource_group:
        return account.stdout.strip()
    group = run(
        "az", "group", "show", "--name", resource_group, "--subscription", subscription,
        check=False, capture=True,
    )  # fmt: skip
    if group.returncode:
        raise SystemExit(
            f"az can't see resource group {resource_group!r} in {subscription!r}."
        )
    return account.stdout.strip()


def create_app(name: str) -> tuple[str, str]:
    """Create a Microsoft Entra app registration and its service principal.

    Returns:
        The app's client ID and its service principal's object ID.

    """
    client_id = az_value(
        "ad", "app", "create", "--display-name", name, "--query", "appId", "-o", "tsv"
    )
    principal_id = az_value(
        "ad", "sp", "create", "--id", client_id, "--query", "id", "-o", "tsv"
    )
    return client_id, principal_id


def assign_role(principal_id: str, principal_type: str, role: str, scope: str) -> None:
    """Assign `role` on `scope`, waiting out a new principal's replication delay.

    A new service principal takes a while to reach every Entra replica, and a role
    assignment made before then fails with PrincipalNotFound.

    Raises:
        SystemExit: if the role can't be assigned within five minutes.

    """
    deadline = time.time() + 300
    while True:
        assignment = run(
            "az", "role", "assignment", "create",
            "--assignee-object-id", principal_id,
            "--assignee-principal-type", principal_type,
            "--role", role, "--scope", scope,
            check=False, capture=True,
        )  # fmt: skip
        if assignment.returncode == 0:
            return
        if time.time() > deadline:
            raise SystemExit(f"Couldn't assign {role}:\n{assignment.stderr}")
        time.sleep(15)


def add_federated_credential(
    client_id: str, name: str, issuer: str, subject: str, scratch: str
) -> None:
    """Let tokens from `issuer` for `subject` sign in as the app."""
    parameters = json_file(
        scratch,
        f"{name}.json",
        {
            "name": name,
            "issuer": issuer,
            "subject": subject,
            "audiences": ["api://AzureADTokenExchange"],
        },
    )
    run(
        "az", "ad", "app", "federated-credential", "create",
        "--id", client_id, "--parameters", f"@{parameters}",
        capture=True,
    )  # fmt: skip


def oidc_subject_prefix(repo: str) -> str:
    """Read the start of the subject in the repo's GitHub Actions OIDC tokens.

    It's `repo:<owner>/<repo>`, or, with GitHub's immutable subjects, the same with
    each name followed by `@<id>`; the repo's settings say which.

    Returns:
        The subject up to the part naming the branch, environment, or event.

    Raises:
        SystemExit: if the repo uses a custom subject template, whose subject this
            can't predict.

    """
    settings = json.loads(
        github.gh_value("api", f"repos/{repo}/actions/oidc/customization/sub")
    )
    if not settings.get("use_default", True):
        raise SystemExit(
            f"{repo} uses a custom OIDC subject template, so the federated "
            "credential's subject can't be predicted."
        )
    return settings["sub_claim_prefix"]


def create_service_connection(
    org_url: str,
    project: str,
    name: str,
    client_id: str,
    tenant: str,
    subscription: str,
    scratch: str,
) -> None:
    """Create a workload identity service connection that signs in as the app.

    Azure DevOps issues the connection's token, so the app gets a federated credential
    for the issuer and subject Azure DevOps assigns it. Every pipeline in the project
    may use it, so no pipeline's first run waits for someone to permit it.
    """
    scope = ("--org", org_url, "--project", project)
    project_id = az_value(
        "devops", "project", "show", *scope, "--query", "id", "-o", "tsv"
    )
    subscription_name = az_value(
        "account", "show", "--subscription", subscription,
        "--query", "name", "-o", "tsv",
    )  # fmt: skip
    config = json_file(
        scratch,
        "service-connection.json",
        {
            "name": name,
            "type": "AzureRM",
            "url": "https://management.azure.com/",
            "authorization": {
                "scheme": "WorkloadIdentityFederation",
                "parameters": {"tenantid": tenant, "serviceprincipalid": client_id},
            },
            "data": {
                "subscriptionId": subscription,
                "subscriptionName": subscription_name,
                "environment": "AzureCloud",
                "scopeLevel": "Subscription",
                "creationMode": "Manual",
            },
            "isShared": False,
            "isReady": True,
            "serviceEndpointProjectReferences": [
                {"projectReference": {"id": project_id, "name": project}, "name": name}
            ],
        },
    )
    endpoint_id = az_value(
        "devops", "service-endpoint", "create",
        "--service-endpoint-configuration", config, *scope,
        "--query", "id", "-o", "tsv",
    )  # fmt: skip
    parameters = az_json(
        "devops", "service-endpoint", "show", "--id", endpoint_id, *scope,
        "--query", "authorization.parameters",
    )  # fmt: skip
    add_federated_credential(
        client_id,
        "azure-devops",
        parameters["workloadIdentityFederationIssuer"],
        parameters["workloadIdentityFederationSubject"],
        scratch,
    )
    run(
        "az", "devops", "service-endpoint", "update", "--id", endpoint_id,
        "--enable-for-all", "true", *scope,
        capture=True,
    )  # fmt: skip
