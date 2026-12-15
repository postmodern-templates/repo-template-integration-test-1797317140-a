"""Create a throwaway Standard repo that reads its CI secrets from Azure Key Vault.

Run it with `mise run integration-test-key-vault-gh` or
`mise run integration-test-key-vault-azdo`. The other integration tests' repos read
platform secrets, so this makes its own, with `secrets_store: Azure Key Vault`. It
runs against HEAD, on demand rather than before every release: the Key Vault runbook
says when, and holds a record of each run, whose row the summary prints.

In the Azure subscription and resource group you name, it creates a key vault and a
Microsoft Entra app registration. It stores the secrets CI reads in the vault under
names that start with the test repo's, then grants the app read access to only those
secrets: Key Vault Secrets User on each one, or, with --permission-model access-policy,
an access policy on an access-policy vault. The test repo signs in as that app: on
GitHub through federated credentials for its main branch and pull requests, on Azure
DevOps through a workload identity service connection. Its setup PR fills in the
repo's Key Vault settings file, which maps each secret to its name in the vault, and the
run checks that each workflow or pipeline reading a secret succeeds. The repo and the
Azure resources stay for inspection; delete them with
`mise run integration-test-key-vault-cleanup-gh` or
`mise run integration-test-key-vault-cleanup-azdo`.

Without the rights to create those in Azure, pass --vault to use an existing vault you
can list, set, and delete secrets in, and an identity that can already read every
secret in it. On GitHub, that's --client-id, an app registration you own; each run adds
federated credentials for its repo, which cleanup removes. On Azure DevOps, it's
--service-connection, an existing one any pipeline may use. Cleanup deletes each run's
secrets from the vault.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import integration_test_azdo as azdo
import integration_test_github as github
from azure_cli import (
    GITHUB_OIDC_ISSUER,
    add_federated_credential,
    assign_role,
    az_json,
    az_value,
    check_azure,
    create_app,
    create_service_connection,
    oidc_subject_prefix,
)
from console import RepoResult, check, heading, run, say, start_log, step, summary
from repo_edits import (
    add_coverage_fixture,
    local_clone_dir,
    local_clones,
    prepare_repo_b,
    remove_clones,
    source_head,
)

# The secrets each platform's CI reads, with code_coverage on for GitHub.
SECRETS = {
    "gh": ("APPRISE_URL", "CODECOV_TOKEN"),
    "azdo": ("APPRISE_URL", "GITHUB_COM_TOKEN"),
}
# A real, harmless HTTPS endpoint, so a notification doesn't fail on delivery.
APPRISE_TEST_URL = "json://httpbin.org/post"
KEY_VAULT_ANSWERS = ("-d", "secrets_store=Azure Key Vault")
GITHUB_SETTINGS = ".github/actions/key-vault-settings/action.yml"
AZDO_SETTINGS = ".azurepipelines/templates/key-vault-settings.yml"
# The GitHub workflow step that reads secrets through the key-vault-secrets action.
KEY_VAULT_STEP = "Read Secrets from Key Vault"
# The tag that marks a vault as this test's, naming the test repo it serves.
RESOURCE_TAG = "integration-test"
SETUP_BRANCH = "integration-test/setup"
SETUP_MESSAGE = "chore: set up the repo for the integration test"


def record_row(args: argparse.Namespace, commit: str, failures: list[str]) -> str:
    """Return the run's row for the Key Vault runbook's Test Records table.

    Returns:
        A Markdown table row, with an empty Notes cell to fill in.

    """
    platform = "GitHub" if args.platform == "gh" else "Azure DevOps"
    if args.vault:
        vault, model = "Existing", "The vault's own"
    else:
        vault = "Temporary"
        model = "Azure RBAC" if args.permission_model == "rbac" else "Access policies"
    result = f"Failed ({len(failures)} checks)" if failures else "Passed"
    date = time.strftime("%Y-%m-%d")
    return f"| {date} | {commit} | {platform} | {vault} | {model} | {result} |  |"


def name_prefix(repo_prefix: str, platform: str) -> str:
    """Return what every name main() gives its repo and Azure resources starts with.

    Returns:
        `<repo_prefix>-integration-test-key-vault-<platform>-`, before the timestamp.

    """
    return f"{repo_prefix}-integration-test-key-vault-{platform}-"


def test_repo_pattern(repo_prefix: str, platform: str) -> re.Pattern[str]:
    """Match the names main() gives its test repos on `platform`, and nothing else.

    Returns:
        A pattern for `<repo_prefix>-integration-test-key-vault-<platform>-<timestamp>`.

    """
    return re.compile(rf"{re.escape(name_prefix(repo_prefix, platform))}\d+")


def vault_secret_name(repo_name: str, name: str) -> str:
    """Return the vault name a run stores secret `name` under.

    Key Vault names allow only letters, digits, and hyphens. Starting with the repo's
    name keeps runs apart in a shared vault, and has the settings file map every
    secret away from its default name.

    Returns:
        `<repo_name>-<name with hyphens for underscores>`.

    """
    return f"{repo_name}-{name.replace('_', '-')}"


def new_vault_name(platform: str, timestamp: int) -> str:
    """Return a name for the run's own vault.

    Vault names are 3 to 24 letters, digits, and hyphens, starting with a letter, and
    unique across Azure; the timestamp makes this one unique. The vault's tag names
    the repo, for cleanup.

    Returns:
        `itkv<platform><timestamp>`.

    """
    return f"itkv{platform}{timestamp}"


def check_vault(vault: str, subscription: str) -> None:
    """Verify az can list an existing vault's secrets, before creating anything.

    Raises:
        SystemExit: if az can't list the vault's secrets.

    """
    result = run(
        "az", "keyvault", "secret", "list", "--vault-name", vault,
        "--subscription", subscription, "--maxresults", "1",
        check=False, capture=True,
    )  # fmt: skip
    if result.returncode:
        raise SystemExit(
            f"az can't list vault {vault!r}'s secrets; the run needs to list, set, and "
            f"delete secrets in it.\n{result.stderr.strip()}"
        )


def create_vault(
    vault: str, repo_name: str, subscription: str, resource_group: str, model: str
) -> str:
    """Create the run's vault, and let the signed-in account write its secrets.

    A vault's creator gets no access to its data under Azure RBAC, so the account gets
    Key Vault Secrets Officer; under access policies, it gets a policy instead.

    Returns:
        The vault's resource ID.

    """
    step(f"Creating vault {vault} ({model})")
    vault_id = az_value(
        "keyvault", "create", "--name", vault, "--resource-group", resource_group,
        "--subscription", subscription, "--retention-days", "7",
        "--enable-rbac-authorization", "true" if model == "rbac" else "false",
        "--tags", f"{RESOURCE_TAG}={repo_name}",
        "--query", "id", "-o", "tsv",
    )  # fmt: skip
    me = az_value("ad", "signed-in-user", "show", "--query", "id", "-o", "tsv")
    step("Letting the signed-in account write the vault's secrets")
    if model == "rbac":
        assign_role(me, "User", "Key Vault Secrets Officer", vault_id)
    else:
        run(
            "az", "keyvault", "set-policy", "--name", vault,
            "--subscription", subscription, "--object-id", me,
            "--secret-permissions", "get", "list", "set", "delete",
            capture=True,
        )  # fmt: skip
    return vault_id


def store_secrets(
    vault: str, subscription: str, values: dict[str, str], scratch: str
) -> None:
    """Set each vault secret in `values`, keyed by its name in the vault.

    Each value goes through a file, never the command line, and isn't logged. A new
    role assignment takes a few minutes to apply, so a refused write is retried.

    Raises:
        SystemExit: if a secret can't be set within five minutes.

    """
    for name, value in values.items():
        path = Path(scratch, name)
        path.write_text(value, encoding="utf-8")
        deadline = time.time() + 300
        try:
            while True:
                result = run(
                    "az", "keyvault", "secret", "set", "--vault-name", vault,
                    "--subscription", subscription, "--name", name,
                    "--file", str(path), "--encoding", "utf-8",
                    "--query", "id", "-o", "tsv",
                    check=False, capture=True,
                )  # fmt: skip
                if result.returncode == 0:
                    break
                if time.time() > deadline:
                    raise SystemExit(f"Couldn't set secret {name}:\n{result.stderr}")
                time.sleep(15)
        finally:
            path.unlink()


def grant_read(
    vault: str,
    vault_id: str,
    subscription: str,
    principal_id: str,
    names: list[str],
    *,
    model: str,
    permissions: tuple[str, ...],
) -> None:
    """Let the app read the run's secrets, and nothing else the vault holds.

    Under Azure RBAC, that's Key Vault Secrets User on each secret. An access policy
    covers the whole vault, but the run's own vault holds only the run's secrets.
    """
    step("Giving the app read access to the run's secrets")
    if model == "rbac":
        for name in names:
            assign_role(
                principal_id,
                "ServicePrincipal",
                "Key Vault Secrets User",
                f"{vault_id}/secrets/{name}",
            )
        return
    run(
        "az", "keyvault", "set-policy", "--name", vault,
        "--subscription", subscription, "--object-id", principal_id,
        "--secret-permissions", *permissions,
        capture=True,
    )  # fmt: skip


def replace_once(
    pattern: str, replace: Callable[[re.Match[str]], str], text: str
) -> str:
    """Replace `pattern`'s one match in `text`.

    Returns:
        The edited text.

    Raises:
        ValueError: if `pattern` doesn't match exactly once, as when the settings file's
            format changed.

    """
    edited, count = re.subn(pattern, replace, text, flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"expected one match for {pattern!r}, found {count}")
    return edited


def fill_github_settings(
    vault: str, client_id: str, tenant: str, mapping: dict[str, str]
) -> Callable[[Path], None]:
    """Return the edit that fills in the key-vault-settings action's outputs.

    Returns:
        A function that edits the settings file in a repo.

    """

    def edit(repo: Path) -> None:
        path = repo / GITHUB_SETTINGS
        text = path.read_text(encoding="utf-8")
        for key, value in (
            ("vault-name", vault),
            ("client-id", client_id),
            ("tenant-id", tenant),
        ):
            text = replace_once(
                rf'^(  {key}:\n(?:    .*\n)*?    value: )""$',
                lambda m, value=value: f"{m[1]}{json.dumps(value)}",
                text,
            )
        for name, vault_name in mapping.items():
            text = replace_once(
                rf"^(      {name}=)\S+$", lambda m, v=vault_name: f"{m[1]}{v}", text
            )
        path.write_text(text, encoding="utf-8", newline="\n")

    return edit


def fill_azdo_settings(
    vault: str, connection: str, mapping: dict[str, str]
) -> Callable[[Path], None]:
    """Return the edit that fills in the key-vault-settings variables template.

    Returns:
        A function that edits the settings file in a repo.

    """

    def edit(repo: Path) -> None:
        path = repo / AZDO_SETTINGS
        text = path.read_text(encoding="utf-8")
        for key, value in (
            ("KEY_VAULT_NAME", vault),
            ("KEY_VAULT_SERVICE_CONNECTION", connection),
        ):
            text = replace_once(
                rf'^(  {key}: )""$',
                lambda m, value=value: f"{m[1]}{json.dumps(value)}",
                text,
            )
        for name, vault_name in mapping.items():
            text = replace_once(
                rf"^(  KEY_VAULT_SECRET_{name}: )\S+$",
                lambda m, v=vault_name: f"{m[1]}{v}",
                text,
            )
        path.write_text(text, encoding="utf-8", newline="\n")

    return edit


def combine(*edits: Callable[[Path], None] | None) -> Callable[[Path], None]:
    """Return one edit that applies each of `edits` that isn't None, in order.

    Returns:
        A function that edits a repo.

    """

    def edit(repo: Path) -> None:
        for each in edits:
            if each:
                each(repo)

    return edit


def run_github(args: argparse.Namespace, scratch: str) -> RepoResult:
    """Create and verify a GitHub test repo.

    Returns:
        The repo's result, for the summary.

    """
    github.check_gh_installed()
    github.check_scopes()
    codecov = github.codecov_token()
    tenant = check_azure(args.subscription, args.resource_group)
    if args.vault:
        check_vault(args.vault, args.subscription)
    login = github.gh_value("api", "user", "--jq", ".login")
    owner = args.owner or login
    timestamp = int(time.time())
    repo_name = f"{name_prefix(args.repo_prefix, 'gh')}{timestamp}"
    repo = f"{owner}/{repo_name}"
    dest = local_clone_dir(repo_name)
    failures: list[str] = []
    mapping = {name: vault_secret_name(repo_name, name) for name in SECRETS["gh"]}

    if args.vault:
        heading(f"A Standard GitHub copy at HEAD, reading secrets from {args.vault}")
        vault, client_id = args.vault, args.client_id
    else:
        heading("A Standard GitHub copy at HEAD, reading secrets from a new vault")
        vault = new_vault_name("gh", timestamp)
        vault_id = create_vault(
            vault, repo_name, args.subscription, args.resource_group,
            args.permission_model,
        )  # fmt: skip
        step(f"Creating app registration {repo_name}")
        client_id, principal_id = create_app(repo_name)
    step("Storing the run's secrets in the vault")
    store_secrets(
        vault,
        args.subscription,
        {mapping["APPRISE_URL"]: APPRISE_TEST_URL, mapping["CODECOV_TOKEN"]: codecov},
        scratch,
    )
    if not args.vault:
        grant_read(
            vault, vault_id, args.subscription, principal_id, list(mapping.values()),
            model=args.permission_model, permissions=("get",),
        )  # fmt: skip
    step(f"Creating {repo} at HEAD ({args.commit[:7]})")
    # leaf=True leaves out the Template answers, so this copy is Standard.
    github.create(
        args.source,
        args.commit,
        repo_name,
        dest,
        owner,
        login,
        "GitHub Pages",
        code_coverage=True,
        leaf=True,
        extra_answers=KEY_VAULT_ANSWERS,
    )
    step("Adding federated credentials for main and pull requests")
    # Named after the repo, so cleanup finds them on a shared app.
    prefix = oidc_subject_prefix(repo)
    add_federated_credential(
        client_id, repo_name, GITHUB_OIDC_ISSUER, f"{prefix}:ref:refs/heads/main",
        scratch,
    )  # fmt: skip
    add_federated_credential(
        client_id, f"{repo_name}-pr", GITHUB_OIDC_ISSUER, f"{prefix}:pull_request",
        scratch,
    )  # fmt: skip

    step("Merging the setup PR, whose PR Validation reads CODECOV_TOKEN")
    run_id = github.open_pr_wait_and_merge(
        repo,
        dest,
        SETUP_BRANCH,
        SETUP_MESSAGE,
        edit=combine(
            fill_github_settings(vault, client_id, tenant, mapping),
            add_coverage_fixture,
            prepare_repo_b(args.source),
        ),
    )
    check(
        failures,
        "PR Validation reads CODECOV_TOKEN from Key Vault",
        github.step_conclusion(repo, int(run_id), KEY_VAULT_STEP) == "success",
    )
    github.check_coverage_upload(repo, run_id, failures)

    step("Checking Maint (Auto): Monthly Maintenance's Copier Update Check")
    maintenance_id = github.monthly_maintenance_run(repo, "copier_update_check")
    conclusion = github.wait_for_run(repo, maintenance_id)
    check(
        failures,
        "Copier Update Check reads APPRISE_URL from Key Vault",
        github.step_conclusion(repo, maintenance_id, KEY_VAULT_STEP) == "success",
    )
    check(failures, "Copier Update Check job succeeds", conclusion == "success")
    return RepoResult(
        "Key Vault repo", repo, dest, failures, url=f"https://github.com/{repo}"
    )


def run_azdo(args: argparse.Namespace, scratch: str) -> RepoResult:
    """Create and verify an Azure DevOps test repo.

    Returns:
        The repo's result, for the summary.

    Raises:
        SystemExit: if --org or --project is missing.

    """
    azdo.check_az_installed()
    azdo.check_azure_devops_extension()
    if not args.org or not args.project:
        raise SystemExit(
            "--org/--project are required. Pass them, or set "
            "INTEGRATION_TEST_AZDO_ORG and INTEGRATION_TEST_AZDO_PROJECT, such as in "
            "mise.local.toml's [env]."
        )
    org_url = f"https://dev.azure.com/{args.org}/"
    azdo.check_access(org_url, args.project)
    tenant = check_azure(args.subscription, args.resource_group)
    if args.vault:
        check_vault(args.vault, args.subscription)
    token = azdo.github_token()
    timestamp = int(time.time())
    repo_name = f"{name_prefix(args.repo_prefix, 'azdo')}{timestamp}"
    dest = local_clone_dir(repo_name)
    failures: list[str] = []
    mapping = {name: vault_secret_name(repo_name, name) for name in SECRETS["azdo"]}

    if args.vault:
        heading(
            f"A Standard Azure DevOps copy at HEAD, reading secrets from {args.vault}"
        )
        vault, connection = args.vault, args.service_connection
    else:
        heading(
            "A Standard Azure DevOps copy at HEAD, reading secrets from a new vault"
        )
        vault = new_vault_name("azdo", timestamp)
        vault_id = create_vault(
            vault, repo_name, args.subscription, args.resource_group,
            args.permission_model,
        )  # fmt: skip
        step(f"Creating app registration {repo_name}")
        client_id, principal_id = create_app(repo_name)
        connection = repo_name
        step(f"Creating service connection {connection}")
        create_service_connection(
            org_url, args.project, connection, client_id, tenant,
            args.subscription, scratch,
        )  # fmt: skip
    step("Storing the run's secrets in the vault")
    store_secrets(
        vault,
        args.subscription,
        {mapping["APPRISE_URL"]: APPRISE_TEST_URL, mapping["GITHUB_COM_TOKEN"]: token},
        scratch,
    )
    if not args.vault:
        # The AzureKeyVault@2 task's docs ask for List as well as Get.
        grant_read(
            vault, vault_id, args.subscription, principal_id, list(mapping.values()),
            model=args.permission_model, permissions=("get", "list"),
        )  # fmt: skip
    step(f"Creating {repo_name} at HEAD ({args.commit[:7]})")
    # The setup checklist azdo.create() returns is for a real project's owner; no step
    # of the Key Vault runbook uses it, so the summary leaves it out.
    azdo.create(
        args.source,
        args.commit,
        repo_name,
        dest,
        args.org,
        args.project,
        code_coverage=False,
        leaf=True,
        extra_answers=KEY_VAULT_ANSWERS,
    )
    result = RepoResult(
        "Key Vault repo",
        repo_name,
        dest,
        failures,
        url=azdo.repo_url(org_url, args.project, repo_name),
    )

    step("Merging the setup PR, whose PR Validation reads GITHUB_COM_TOKEN")
    try:
        azdo.open_pr_wait_and_merge(
            org_url,
            args.project,
            repo_name,
            dest,
            SETUP_BRANCH,
            SETUP_MESSAGE,
            edit=combine(
                fill_azdo_settings(vault, connection, mapping),
                prepare_repo_b(args.source),
            ),
        )
    except SystemExit as error:
        # Nothing later can pass without the settings on main.
        check(
            failures,
            "PR Validation reads GITHUB_COM_TOKEN and passes",
            False,
            str(error),
        )
        return result
    check(failures, "PR Validation reads GITHUB_COM_TOKEN and passes", True)

    for job in ("copier_update_check", "renovate", "repo_health_check"):
        step(f"Checking Maint (Auto) - Monthly Maintenance's {job} job")
        outcome = azdo.run_monthly_maintenance_job(
            org_url, args.project, repo_name, job
        )
        check(
            failures,
            f"Monthly Maintenance's {job} job reads its secrets and succeeds",
            outcome == "succeeded",
            outcome,
        )
    return result


# A thing cleanup() deletes: what it lists, and the command that deletes it.
Deletion = tuple[str, tuple[str, ...]]


def find_azure_resources(
    pattern: re.Pattern[str], subscription: str, resource_group: str
) -> list[Deletion]:
    """Find the vaults and app registrations runs created, by the repo they serve.

    A deleted vault stays recoverable for its retention period unless purged, so each
    vault's deletion is followed by its purge. Deleting an app registration deletes its
    service principal too, and role assignments and access policies go with the vault.

    Returns:
        Each vault's deletion and purge, then the apps.

    """
    vaults = az_json(
        "keyvault", "list", "--resource-group", resource_group,
        "--subscription", subscription,
        "--query", f'[].{{name:name,repo:tags."{RESOURCE_TAG}"}}',
    )  # fmt: skip
    # Every app in the tenant, matched by name below; see the Helm integration test for
    # why not --filter or --show-mine.
    apps = az_json(
        "ad", "app", "list", "--all", "--query", "[].{name:displayName,appId:appId}"
    )
    deletions: list[Deletion] = []
    for vault in vaults or []:
        if vault["repo"] and pattern.fullmatch(vault["repo"]):
            name = vault["name"]
            sub = ("--subscription", subscription)
            deletions += [
                (f"vault {name}", ("az", "keyvault", "delete", "--name", name, *sub)),
                (
                    f"deleted vault {name} (purge)",
                    ("az", "keyvault", "purge", "--name", name, *sub),
                ),
            ]
    deletions += [
        (
            f"app registration {a['name']}",
            ("az", "ad", "app", "delete", "--id", a["appId"]),
        )
        for a in apps or []
        if pattern.fullmatch(a["name"])
    ]
    return deletions


def find_shared_resources(
    args: argparse.Namespace, pattern: re.Pattern[str]
) -> list[Deletion]:
    """Find what runs left in an existing vault and app registration.

    Returns:
        The secrets each run stored in --vault, then the federated credentials each run
        added to --client-id.

    """
    deletions: list[Deletion] = []
    if args.vault:
        secrets = az_json(
            "keyvault", "secret", "list", "--vault-name", args.vault,
            "--subscription", args.subscription, "--query", "[].name",
        )  # fmt: skip
        run_secret = re.compile(rf"({pattern.pattern})-[A-Z0-9-]+")
        deletions += [
            (
                f"secret {args.vault}/{name}",
                (
                    "az",
                    "keyvault",
                    "secret",
                    "delete",
                    "--vault-name",
                    args.vault,
                    "--subscription",
                    args.subscription,
                    "--name",
                    name,
                ),
            )  # fmt: skip
            for name in secrets or []
            if run_secret.fullmatch(name)
        ]
    if args.client_id:
        credentials = az_json(
            "ad", "app", "federated-credential", "list", "--id", args.client_id,
            "--query", "[].{id:id,name:name}",
        )  # fmt: skip
        run_credential = re.compile(rf"({pattern.pattern})(-pr)?")
        deletions += [
            (
                f"federated credential {c['name']}",
                (
                    "az",
                    "ad",
                    "app",
                    "federated-credential",
                    "delete",
                    "--id",
                    args.client_id,
                    "--federated-credential-id",
                    c["id"],
                ),
            )  # fmt: skip
            for c in credentials or []
            if run_credential.fullmatch(c["name"])
        ]
    return deletions


def find_github_repos(
    args: argparse.Namespace, pattern: re.Pattern[str]
) -> list[Deletion]:
    """Find this test's GitHub repos under --owner.

    Returns:
        The repos.

    """
    github.check_gh_installed()
    owner = args.owner or github.gh_value("api", "user", "--jq", ".login")
    repos = json.loads(
        github.gh_value("repo", "list", owner, "--limit", "1000", "--json", "name")
    )
    return [
        (
            f"repo {owner}/{r['name']}",
            ("gh", "repo", "delete", f"{owner}/{r['name']}", "--yes"),
        )
        for r in repos
        if pattern.fullmatch(r["name"])
    ]


def find_azdo_resources(
    args: argparse.Namespace, pattern: re.Pattern[str]
) -> list[Deletion]:
    """Find this test's pipelines, service connections, and repos in the project.

    Deleting a repo leaves its pipelines behind, so they're matched by their
    `[<repo>] ` name prefix, and deleted first.

    Returns:
        The pipelines, then the service connections, then the repos.

    Raises:
        SystemExit: if --org or --project is missing.

    """
    if not args.org or not args.project:
        raise SystemExit("--org/--project are required to clean up Azure DevOps.")
    scope = ("--org", f"https://dev.azure.com/{args.org}/", "--project", args.project)
    query = ("--query", "[].{id:id,name:name}")
    pipeline_name = re.compile(rf"\[({pattern.pattern})\] ")
    pipelines = az_json("pipelines", "list", *scope, *query)
    connections = az_json("devops", "service-endpoint", "list", *scope, *query)
    repos = az_json("repos", "list", *scope, *query)
    return [
        *(
            (
                f"pipeline {x['name']}",
                ("az", "pipelines", "delete", "--id", str(x["id"]), *scope, "--yes"),
            )
            for x in pipelines
            if pipeline_name.match(x["name"])
        ),
        *(
            (
                f"service connection {x['name']}",
                (
                    "az",
                    "devops",
                    "service-endpoint",
                    "delete",
                    "--id",
                    x["id"],
                    *scope,
                    "--yes",
                ),
            )  # fmt: skip
            for x in connections
            if pattern.fullmatch(x["name"])
        ),
        *(
            (
                f"repo {x['name']}",
                ("az", "repos", "delete", "--id", x["id"], *scope, "--yes"),
            )
            for x in repos
            if pattern.fullmatch(x["name"])
        ),
    ]


def cleanup(args: argparse.Namespace) -> None:
    """Delete every repo and Azure resource main() created on `args.platform`.

    It finds them by name, so it covers runs that stopped partway. It lists everything,
    then asks.

    Raises:
        SystemExit: if anything couldn't be deleted.

    """
    pattern = test_repo_pattern(args.repo_prefix, args.platform)
    check_azure(args.subscription, args.resource_group)
    # Azure first: Azure DevOps won't delete a service connection while its app
    # registration still has federated credentials, which deleting the app removes.
    deletions = find_shared_resources(args, pattern)
    if args.resource_group:
        deletions += find_azure_resources(
            pattern, args.subscription, args.resource_group
        )
    if args.platform == "gh":
        deletions += find_github_repos(args, pattern)
        clones = local_clones(pattern, "github.com")
    else:
        deletions += find_azdo_resources(args, pattern)
        clones = local_clones(pattern, "dev.azure.com")
    if not deletions and not clones:
        say(
            "No Key Vault integration-test repos, Azure resources, or clones to delete."
        )
        return
    say("Key Vault integration-test resources and local clones to delete:")
    for label, _ in deletions:
        say(f"  {label}")
    for clone in clones:
        say(f"  clone {clone}")
    if not github.confirm("Delete all of these?", yes=args.yes):
        say("Nothing deleted.")
        return
    # One failed deletion doesn't stop the rest; a rerun finds whatever's left.
    failed = [
        label
        for label, command in deletions
        if run(*command, check=False).returncode != 0
    ]
    deleted = remove_clones(clones)
    say(
        f"Deleted {len(deletions) - len(failed)} of {len(deletions)} resource(s) and "
        f"{deleted} of {len(clones)} local clone(s)."
    )
    for label in failed:
        say(f"  Couldn't delete {label}; see the error above.")
    if failed or deleted < len(clones):
        raise SystemExit(1)


def check_args(args: argparse.Namespace) -> None:
    """Check that the Azure arguments name either new resources or existing ones.

    Raises:
        SystemExit: if a required Azure argument is missing.

    """
    hint = "Pass it, or set {} in mise.local.toml's [env]."
    if not args.subscription:
        raise SystemExit(
            "--subscription is required. "
            + hint.format("INTEGRATION_TEST_AZURE_SUBSCRIPTION")
        )
    if not args.vault and not args.resource_group:
        raise SystemExit(
            "--resource-group is required, for the run to create a vault in; or pass "
            "--vault to use an existing one. "
            + hint.format("INTEGRATION_TEST_AZURE_RESOURCE_GROUP")
        )
    if args.vault and not args.cleanup:
        if args.platform == "gh" and not args.client_id:
            raise SystemExit(
                "--vault needs --client-id on GitHub: an app registration you own "
                "that can read every secret in the vault. "
                + hint.format("INTEGRATION_TEST_AZURE_CLIENT_ID")
            )
        if args.platform == "azdo" and not args.service_connection:
            raise SystemExit(
                "--vault needs --service-connection on Azure DevOps: one that can read "
                "every secret in the vault, which any pipeline may use. "
                + hint.format("INTEGRATION_TEST_AZDO_SERVICE_CONNECTION")
            )


def main() -> None:
    """Create and verify one throwaway Standard repo, or clean up past runs.

    Raises:
        SystemExit: if required arguments are missing, or if any check failed (after
            printing every check's result; see check()).

    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=("gh", "azdo"), required=True)
    parser.add_argument("--source", help="Copier template source URL")
    parser.add_argument("--repo-prefix", required=True, help="This repo's own name")
    # mise passes the tasks' `usage` flags as usage_* environment variables.
    parser.add_argument(
        "--subscription",
        default=os.environ.get("usage_subscription")
        or os.environ.get("INTEGRATION_TEST_AZURE_SUBSCRIPTION"),
        help="Azure subscription for the test vault",
    )
    parser.add_argument(
        "--resource-group",
        default=os.environ.get("usage_resource_group")
        or os.environ.get("INTEGRATION_TEST_AZURE_RESOURCE_GROUP"),
        help="Resource group to create the test vault in",
    )
    parser.add_argument(
        "--permission-model",
        choices=("rbac", "access-policy"),
        default=os.environ.get("usage_permission_model") or "rbac",
        help="The new vault's permission model",
    )
    parser.add_argument(
        "--vault",
        default=os.environ.get("usage_vault")
        or os.environ.get("INTEGRATION_TEST_AZURE_KEY_VAULT"),
        help="Existing vault to store the run's secrets in, instead of creating one",
    )
    parser.add_argument(
        "--client-id",
        default=os.environ.get("usage_client_id")
        or os.environ.get("INTEGRATION_TEST_AZURE_CLIENT_ID"),
        help="GitHub: existing app registration that can read --vault's secrets",
    )
    parser.add_argument(
        "--service-connection",
        default=os.environ.get("usage_service_connection")
        or os.environ.get("INTEGRATION_TEST_AZDO_SERVICE_CONNECTION"),
        help="Azure DevOps: existing service connection that can read --vault",
    )
    parser.add_argument(
        "--owner",
        default=os.environ.get("usage_owner"),
        help="GitHub user or organization for the test repo",
    )
    parser.add_argument(
        "--org",
        default=os.environ.get("usage_org")
        or os.environ.get("INTEGRATION_TEST_AZDO_ORG"),
        help="Azure DevOps organization",
    )
    parser.add_argument(
        "--project",
        default=os.environ.get("usage_project")
        or os.environ.get("INTEGRATION_TEST_AZDO_PROJECT"),
        help="Azure DevOps project",
    )
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="Skip creating a repo; delete every repo and Azure resource a run made.",
    )
    parser.add_argument(
        "--yes", action="store_true", help="Don't ask before --cleanup deletes."
    )
    args = parser.parse_args()
    check_args(args)
    log_dir = start_log(f"key-vault-{args.platform}")
    say(f"Logging this run to {log_dir}")

    if args.cleanup:
        cleanup(args)
        return
    if not args.source:
        raise SystemExit("--source is required.")
    args.commit = source_head(args.source)
    with tempfile.TemporaryDirectory() as scratch:
        if args.platform == "gh":
            result = run_github(args, scratch)
        else:
            result = run_azdo(args, scratch)
    summary([result])
    say("\n  Record this run in the Key Vault runbook's Test Records table:")
    say(f"  {record_row(args, args.commit[:7], result.failures)}")
    if result.failures:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("\nStopped. Run the cleanup task to delete what this run created.")
