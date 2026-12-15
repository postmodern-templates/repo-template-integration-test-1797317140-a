"""Create two throwaway repos from this template and verify them.

Run it with `mise run integration-test-gh`. It works through your own gh and Git
Credential Manager sessions, and leaves both repos for you to inspect and delete. The
script itself isn't templated: the task passes this repo's source URL and name as
arguments.

It always runs against HEAD, to verify a release candidate on main before a release.
Each run creates two repos with different answers, to cover more combinations. Repo A
is a `copier copy` with `zensical_target: GitHub Pages` and `code_coverage` on. Repo B
is a copy at the last stable tag with `zensical_target: docs-site Directory in Repo`
and `code_coverage` off, left for you to update to HEAD as the runbook's Repo B
section says; main()'s docstring says why that's manual.

Each check prints a PASS or FAIL line as it runs, and each repo gets a summary at the
end. A failure doesn't stop the run. It checks only what needs a real GitHub API call
or workflow run; `tests/` covers what a local render can (structure, Jinja and YAML
validity, links, nav).
"""

import argparse
import json
import os
import re
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path

from console import (
    RepoResult,
    ask,
    check,
    heading,
    run,
    save_log,
    say,
    start_log,
    step,
    summary,
)
from docs_links import docs_page_url
from repo_edits import (
    ABANDONED_PACKAGE,
    ABANDONED_REPO,
    BROKEN_LINK_URL,
    DOCS_CHANGE_BRANCH,
    DOCS_CHANGE_TEXT,
    MISE_ACTION_LOCKED_MESSAGE,
    OLD_EXTRA_PACKAGE,
    PREK_ALL_FILES_MESSAGE,
    RELOCK_COMMIT,
    VULNERABLE_PACKAGE,
    add_docs_change,
    local_clone_dir,
    local_clones,
    prepare_repo_a,
    prepare_repo_b,
    push_broken_link,
    push_older_recorded_version,
    remove_clones,
    repo_b_clone,
    source_head,
    template_docs_root,
)
from web_checks import broken_images, broken_links, fetch_text, fetch_until, links

# Default `gh auth login` scopes cover both; see the Secrets and Tokens docs page.
REQUIRED_SCOPES = ("repo", "workflow")

MONTHLY_MAINTENANCE = "maint-auto-monthlymaintenance.yml"

# The workflow Monthly Maintenance's Copier Update Check job replaced. Repo B starts at
# the last release, so it has this until you update it. Remove once the last release
# has Monthly Maintenance.
LEGACY_COPIER_UPDATE_CHECK = "maint-auto-copierupdatecheck.yml"

# The status check settings.yml.jinja's ruleset requires before a PR can merge: PR
# Validation's `tests` job.
REQUIRED_CHECK = "tests"

# The workflow that relocks mise on each Renovate push.
RELOCK_WORKFLOW = "maint-auto-renovaterelock.yml"

# Must match _tasks' project_description -d flag in create() below.
PROJECT_DESCRIPTION = "Integration Test - NOT FOR PUBLIC USE, safe to delete"

# Must match .github/settings.yml.jinja's `labels:` list. The repo also keeps
# GitHub's default labels, which settings.yml leaves alone.
EXPECTED_LABELS = frozenset({"awaiting pr", "blocked"})

SCRATCH_FILE_CONTENT = "# Integration Test Scratch File\n\nSafe to ignore or delete.\n"


def gh_value(*args: str, echo: bool = True) -> str:
    """Run `gh <args>` and return its trimmed stdout.

    Returns:
        The command's stdout, stripped of surrounding whitespace.

    """
    return run("gh", *args, capture=True, echo=echo).stdout.strip()


def confirm(prompt: str, *, yes: bool) -> bool:
    """Ask a yes/no question, unless `yes` already answered it.

    With no terminal to answer from, the answer is no.

    Returns:
        True to go ahead.

    """
    if yes:
        return True
    try:
        return ask(f"{prompt} [y/N] ").strip().lower() == "y"
    except EOFError:
        return False


def test_repo_pattern(repo_prefix: str) -> re.Pattern[str]:
    """Match the names main() gives its test repos, and nothing else.

    Returns:
        A pattern for `<repo_prefix>-integration-test-<timestamp>-a` (or `-b`).

    """
    return re.compile(rf"{re.escape(repo_prefix)}-integration-test-\d+-[ab]")


def check_gh_installed() -> None:
    """Verify the `gh` CLI is resolvable on PATH.

    Without this, a missing `gh` surfaces as a raw FileNotFoundError traceback from
    deep inside the first real `gh` call instead of a clear message up front.

    Raises:
        SystemExit: if `gh` can't be found.

    """
    if shutil.which("gh") is None:
        raise SystemExit(
            "GitHub CLI ('gh') not found on PATH. Install it: https://cli.github.com"
        )


def check_scopes() -> None:
    """Verify the active gh token has every scope this script needs.

    `gh auth status` reports a classic token's granted scopes (sourced from GitHub's
    own X-OAuth-Scopes API response) as a human-readable "Token scopes: 'a', 'b'" line;
    there's no dedicated --json field for this, so this greps that line instead of
    querying the API directly a second time.

    Raises:
        SystemExit: if any of REQUIRED_SCOPES is missing.

    """
    status = run("gh", "auth", "status", check=False, capture=True)
    output = status.stdout + status.stderr
    missing = [scope for scope in REQUIRED_SCOPES if f"'{scope}'" not in output]
    if missing:
        raise SystemExit(
            f"Token is missing required scope(s): {', '.join(missing)}. See "
            f"{docs_page_url('reference/token-permissions.md')} for what this token "
            "needs."
        )


def template_answers(*, leaf: bool) -> list[str]:
    """Return the -d flags that make a test repo a Template project.

    A leaf template's projects can't be templates, so a leaf template source gets none.
    Otherwise the repo is an extensible template, which exercises everything a template
    can be.

    Returns:
        Copier -d arguments.

    """
    if leaf:
        return []
    return ["-d", "project_type=Template", "-d", "extensible_template=true"]


def create(
    source: str,
    vcs_ref: str,
    repo_name: str,
    dest: str,
    owner: str,
    login: str,
    zensical_target: str,
    *,
    code_coverage: bool,
    leaf: bool = False,
    extra_answers: tuple[str, ...] = (),
) -> None:
    """Run the template to create the test repo.

    `extra_answers` adds -d arguments, for answers this function doesn't set, such as
    a child template's own questions.

    `github_username` is set to `login`, the account gh is logged in as, instead of
    auto-detected from local git config, and `github_org` to `owner` when that's another
    account. copier.yml.jinja templates `.github/settings.yml` (such as `homepage`) from
    `github_repo_owner`, which they determine, so an auto-detected value that differs
    from `owner` would break verify() for an unrelated reason.

    `zensical_target` and `code_coverage` are explicit, so the two repos can cover
    different values instead of both getting each question's default.

    `--defaults` covers the questions without an explicit -d below (such as
    author_name); without it, copier prompts for them. Explicit -d values take priority
    over --defaults.
    """
    run(
        "copier",
        "copy",
        "--trust",
        "--defaults",
        f"--vcs-ref={vcs_ref}",
        "-d",
        f"repo_name={repo_name}",
        "-d",
        "repo_setup_actions=Create Repo",
        "-d",
        "developer_platform=GitHub",
        "-d",
        f"github_username={login}",
        "-d",
        f"github_org={owner if owner != login else 'None'}",
        "-d",
        f"project_description={PROJECT_DESCRIPTION}",
        *template_answers(leaf=leaf),
        "-d",
        "project_name=Integration Test",
        "-d",
        "project_visibility=Public",
        "-d",
        "license=MIT",
        "-d",
        "lifecycle=Pre-Alpha",
        "-d",
        f"zensical_target={zensical_target}",
        "-d",
        f"code_coverage={'true' if code_coverage else 'false'}",
        *extra_answers,
        source,
        dest,
    )


def latest_stable_tag(source: str) -> str:
    """Find this template's most recent stable (non-prerelease) release tag.

    Uses `git ls-remote --tags` so it works directly against `source` without a local
    clone. Matches strict `vX.Y.Z` tags only (excluding prereleases like
    `v1.1.0-alpha.0`) and sorts by parsed version, not lexically; a plain string
    sort would put `v0.7.9` after `v0.7.20`.

    Returns:
        The latest matching tag name, e.g. "v0.7.20".

    Raises:
        SystemExit: if no matching tag is found.

    """
    result = run("git", "ls-remote", "--tags", source, capture=True)
    versions = []
    for line in result.stdout.splitlines():
        match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", line.rsplit("refs/tags/", 1)[-1])
        if match:
            versions.append(tuple(int(g) for g in match.groups()))
    if not versions:
        raise SystemExit(f"No stable (vX.Y.Z) tags found at {source!r}")
    return "v" + ".".join(map(str, max(versions)))


def list_tags(repo: str) -> set[str]:
    """Return every tag currently pushed to `repo`.

    Returns:
        The set of tag names (annotated tags' dereferenced `^{}` duplicates dropped).

    """
    result = run(
        "git", "ls-remote", "--tags", f"https://github.com/{repo}", capture=True
    )
    tags = set()
    for line in result.stdout.splitlines():
        ref = line.rsplit("refs/tags/", 1)[-1]
        if not ref.endswith("^{}"):
            tags.add(ref)
    return tags


def latest_run_id(repo: str, workflow_file: str, *, event: str) -> str:
    """Return the most recent run's ID for a workflow and event, or "" if none exist.

    Filtering by event matters for a workflow with more than one trigger, such as
    release-auto-preparereleasepr.yml: a push from a merge and a manual dispatch each
    start a run, and either can be the newest.

    Returns:
        The run ID as a string, or "".

    """
    return gh_value(
        "run",
        "list",
        "--repo",
        repo,
        "--workflow",
        workflow_file,
        "--event",
        event,
        "--limit",
        "1",
        "--json",
        "databaseId",
        "-q",
        '.[0].databaseId // ""',
    )


def wait_for_new_run(
    repo: str, workflow_file: str, before_id: str, *, event: str, timeout: int = 60
) -> int:
    """Poll for a new run of `workflow_file` to appear after `before_id`.

    GitHub takes a few seconds to create a run after a dispatch or push, and there's
    no API to wait for that directly, so this just polls `gh run list` for a change.

    Returns:
        The new run's ID.

    Raises:
        SystemExit: if no new run appears within `timeout` seconds.

    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = latest_run_id(repo, workflow_file, event=event)
        if current and current != before_id:
            return int(current)
        time.sleep(5)
    raise SystemExit(f"Timed out waiting for a new run of {workflow_file} in {repo}")


def dispatch_workflow(
    repo: str,
    workflow_file: str,
    *,
    inputs: dict[str, str] | None = None,
    ref: str | None = None,
) -> int:
    """Dispatch a workflow_dispatch workflow and return the resulting run's ID.

    Returns:
        The new run's ID.

    """
    before = latest_run_id(repo, workflow_file, event="workflow_dispatch")
    args = ["gh", "workflow", "run", workflow_file, "--repo", repo]
    if ref:
        args += ["--ref", ref]
    for key, value in (inputs or {}).items():
        args += ["-f", f"{key}={value}"]
    run(*args)
    return wait_for_new_run(repo, workflow_file, before, event="workflow_dispatch")


def open_pr_wait_and_merge(
    repo: str,
    dest: str,
    branch: str,
    commit_message: str,
    filename: str = "",
    *,
    edit: Callable[[Path], None] | None = None,
) -> str:
    """Open a passing PR and merge it, the only way commits reach main.

    The PR adds a scratch file named `filename`, or makes `edit`'s changes instead.

    Branch protection requires every change to go through a PR, even from the repo
    owner, so a direct `git push` to main is rejected. Merging a PR also matches how
    release-auto-preparereleasepr.yml starts in practice: from the push GitHub makes
    when a PR merges.

    Returns:
        The ID of the workflow run behind the PR's REQUIRED_CHECK.

    """
    run("git", "checkout", "main", cwd=dest)
    run("git", "pull", cwd=dest)
    run("git", "switch", "-c", branch, cwd=dest)
    if edit is None:
        Path(dest, filename).write_text(SCRATCH_FILE_CONTENT, newline="\n")
    else:
        edit(Path(dest))
    run("git", "add", "-A", cwd=dest)
    run("git", "commit", "-m", commit_message, cwd=dest)
    run("git", "push", "-u", "origin", branch, cwd=dest)
    pr_url = gh_value(
        "pr",
        "create",
        "--repo",
        repo,
        "--head",
        branch,
        "--base",
        "main",
        "--title",
        commit_message,
        "--body",
        "Integration test.",
    )
    pr_number = pr_url.rstrip("/").rsplit("/", 1)[-1]
    checks = wait_for_pr_checks(repo, pr_number)
    merge_pr(repo, pr_number)
    run("git", "checkout", "main", cwd=dest)
    run("git", "pull", cwd=dest)
    return next(
        match[1]
        for c in checks
        if c.get("name") == REQUIRED_CHECK
        and (match := re.search(r"/actions/runs/(\d+)/", c.get("detailsUrl") or ""))
    )


def wait_for_pr_checks(repo: str, pr_number: str) -> list[dict]:
    """Poll a PR's workflow checks until they all complete, and confirm they passed.

    Only GitHub Actions checks (those with a workflowName) count. Another app's checks,
    such as Codecov's, aren't required to merge and can stay in progress indefinitely,
    as Codecov's did on a new repo's setup PR. check_coverage_upload() covers the
    upload itself.

    Two force-pushes in quick succession can leave a `CANCELLED` entry beside the newer
    run for the same check name, since `test-auto-prvalidation.yml`'s concurrency group
    cancels the superseded run. Only each check name's latest entry reflects the PR, so
    older duplicates are dropped.

    That isn't enough on its own: a cancelled run can show as COMPLETED before its
    replacement even appears, and the two have completed within the same second. So an
    "all complete" result counts only once the same snapshot shows on two polls in a
    row, which gives a new replacement run time to appear. It also needs REQUIRED_CHECK
    among them: a run still queued for a runner hasn't reported yet, and the ruleset
    won't let the PR merge without it.

    Returns:
        Each check's latest status, as `gh pr view --json statusCheckRollup` gives it.

    Raises:
        SystemExit: if the checks don't all complete in time, or don't all pass.

    """
    print(f"Waiting for PR {pr_number}'s checks in {repo}...")
    latest: list[dict] = []
    stable = False
    for _ in range(90):
        rollup = json.loads(
            gh_value(
                "pr", "view", pr_number, "--repo", repo, "--json", "statusCheckRollup",
                echo=False,
            )
        )["statusCheckRollup"]  # fmt: skip
        latest_by_name: dict[str, dict] = {}
        for status_check in rollup:
            if not status_check.get("workflowName"):
                continue
            name = status_check.get("name")
            existing = latest_by_name.get(name)
            if existing is None or (status_check.get("completedAt") or "") >= (
                existing.get("completedAt") or ""
            ):
                latest_by_name[name] = status_check
        new_latest = list(latest_by_name.values())
        all_complete = any(c.get("name") == REQUIRED_CHECK for c in new_latest) and all(
            c.get("status") == "COMPLETED" for c in new_latest
        )
        if all_complete and stable and new_latest == latest:
            latest = new_latest
            break
        stable = all_complete
        latest = new_latest
        time.sleep(10)
    for run_id in {
        match[1]
        for c in latest
        if (match := re.search(r"/actions/runs/(\d+)/", c.get("detailsUrl") or ""))
    }:
        save_run_log(repo, run_id)
    if not latest or not all(c.get("conclusion") == "SUCCESS" for c in latest):
        raise SystemExit(f"PR {pr_number} in {repo} didn't pass its checks: {latest!r}")
    return latest


def merge_pr(repo: str, pr_number: str) -> None:
    """Squash-merge a PR whose checks passed.

    Raises:
        SystemExit: if GitHub refuses the merge, with its reason.

    """
    result = run(
        "gh", "pr", "merge", pr_number, "--repo", repo, "--squash", "--delete-branch",
        check=False, capture=True,
    )  # fmt: skip
    if result.returncode:
        reason = (result.stderr or result.stdout).strip()
        raise SystemExit(f"Couldn't merge PR {pr_number} in {repo}: {reason}")


def save_run_log(repo: str, run_id: int | str) -> None:
    """Save a finished workflow run's full log to the run's log directory."""
    log = run(
        "gh", "run", "view", str(run_id), "--repo", repo, "--log",
        check=False, capture=True, echo=False,
    )  # fmt: skip
    save_log(f"{repo.rsplit('/', 1)[-1]}-run-{run_id}.log", log.stdout)


def wait_for_run(repo: str, run_id: int, *, timeout: int = 1800) -> str:
    """Wait for a run to finish, save its log, and return its conclusion.

    Polls quietly instead of `gh run watch`, whose live display would flood the run's
    log. The caller decides which conclusion it wanted: some runs, such as a
    deliberately broken PR's, are meant to fail.

    Returns:
        The run's conclusion, e.g. "success" or "failure"; "timed out" if `timeout`
        seconds pass without the run completing.

    """
    print(f"Waiting for run {run_id} in {repo}...")
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = json.loads(
            gh_value(
                "run", "view", str(run_id), "--repo", repo,
                "--json", "status,conclusion",
                echo=False,
            )
            or "{}"
        )  # fmt: skip
        if info.get("status") == "completed":
            save_run_log(repo, run_id)
            return info.get("conclusion", "unknown")
        time.sleep(10)
    return "timed out"


def step_conclusion(repo: str, run_id: int, step_name: str) -> str | None:
    """Find one named step's conclusion across every job in a run.

    Returns:
        The step's conclusion (e.g. "success", "skipped"), or None if no step by that
        name is found.

    """
    jobs = json.loads(
        gh_value("run", "view", str(run_id), "--repo", repo, "--json", "jobs")
    )["jobs"]
    for job in jobs:
        for job_step in job["steps"]:
            if job_step["name"] == step_name:
                return job_step["conclusion"]
    return None


def report_settings_checks(
    repo: str,
    homepage: str,
    failures: list[str],
    *,
    zensical_ghpages: bool,
    dependabot_alerts: bool,
) -> None:
    """Report each part of .github/settings.yml the copy should have applied.

    Covers the `repository`, `actions`, `labels`, `rulesets`, and `environments`
    blocks; every top-level key that file sets, not just a sample of them. verify()
    checks `pages`. The `github-pages` environment only exists when `zensical_ghpages`
    is true: settings.yml.jinja only declares it in that case. With
    `dependabot_alerts`, also checks the Dependabot alerts that creating the repo, or
    the update that adds them, turns on alongside the file.
    """
    repo_data = json.loads(
        run("gh", "api", f"repos/{repo}", check=False, capture=True).stdout or "{}"
    )
    check(
        failures,
        "repo description matches settings.yml",
        repo_data.get("description") == PROJECT_DESCRIPTION,
    )
    check(
        failures,
        "repo homepage matches settings.yml",
        (repo_data.get("homepage") or "") == homepage,
        f"got {repo_data.get('homepage')!r}, expected {homepage!r}",
    )
    check(
        failures,
        "delete_branch_on_merge is set",
        repo_data.get("delete_branch_on_merge") is True,
    )

    labels = run(
        "gh",
        "api",
        f"repos/{repo}/labels",
        "--jq",
        ".[].name",
        check=False,
        capture=True,
    )
    check(
        failures,
        "settings.yml's labels exist",
        EXPECTED_LABELS <= set(labels.stdout.splitlines()),
    )

    rulesets = run(
        "gh",
        "api",
        f"repos/{repo}/rulesets",
        "--jq",
        ".[].name",
        check=False,
        capture=True,
    )
    check(
        failures,
        "default-branch-protection ruleset exists",
        "default-branch-protection" in rulesets.stdout.split(),
    )

    if dependabot_alerts:
        # 204 when alerts are on, 404 when they're off.
        alerts = run(
            "gh", "api", f"repos/{repo}/vulnerability-alerts", check=False, capture=True
        )
        check(
            failures, "Dependabot alerts are on", alerts.returncode == 0, alerts.stderr
        )

    workflow_permissions = json.loads(
        run(
            "gh",
            "api",
            f"repos/{repo}/actions/permissions/workflow",
            check=False,
            capture=True,
        ).stdout
        or "{}"
    )
    check(
        failures,
        "workflows can open pull requests",
        workflow_permissions.get("can_approve_pull_request_reviews") is True,
        f"got {workflow_permissions!r}",
    )

    if not zensical_ghpages:
        return
    environments = run(
        "gh",
        "api",
        f"repos/{repo}/environments",
        "--jq",
        "[.environments[].name]",
        check=False,
        capture=True,
    )
    check(
        failures,
        "github-pages environment exists",
        "github-pages" in json.loads(environments.stdout or "[]"),
    )


def verify(
    repo: str, dest: str, failures: list[str], *, zensical_ghpages: bool
) -> None:
    """Assert the created repo's real remote state matches what repo setup should do.

    `zensical_ghpages` gates the Pages-specific check: GitHub Pages is only enabled
    (and `/pages` only returns anything) when the repo was created with
    `zensical_target: GitHub Pages`. A copy at a release before gh-settings skips the
    settings checks: that release relied on the Settings GitHub App, which the upgrade
    guide has users remove, so check_post_update() checks them once
    `mise run sync-repo-settings` has applied the updated file.

    Raises:
        SystemExit: only if the repo itself can't be found; every other assertion
            is recorded via check() instead, since a real value here doesn't prevent
            the rest of this script's checks from being meaningful.

    """
    step(f"Verifying {repo}")
    repo_view = run(
        "gh", "repo", "view", repo, "--json", "visibility", check=False, capture=True
    )
    if repo_view.returncode != 0:
        raise SystemExit(f"Repo {repo!r} not found; did create() fail?")
    visibility = json.loads(repo_view.stdout)["visibility"]
    check(
        failures,
        "repo visibility is Public",
        visibility == "PUBLIC",
        f"got {visibility!r}",
    )

    if zensical_ghpages:
        pages_build_type = gh_value("api", f"repos/{repo}/pages", "-q", ".build_type")
        check(
            failures,
            "GitHub Pages build_type is workflow",
            pages_build_type == "workflow",
            f"got {pages_build_type!r}",
        )
        unrestricted = gh_value(
            "api",
            f"repos/{repo}/environments/github-pages",
            "-q",
            ".deployment_branch_policy == null",
        )
        check(
            failures,
            "github-pages environment has no deployment branch restriction",
            unrestricted == "true",
            f"got {unrestricted!r}",
        )

    run("gh", "api", f"repos/{repo}/contents/.github/workflows", capture=True)

    # The copy's gh-settings task applies .github/settings.yml before create() returns.
    if not uses_gh_settings(dest):
        say(
            "  [SKIP] settings.yml checks: this release applied it with the Settings "
            "GitHub App; they run after the update, once sync-repo-settings applies it"
        )
        return
    report_settings_checks(
        repo,
        settings_homepage(dest),
        failures,
        zensical_ghpages=zensical_ghpages,
        dependabot_alerts=turns_on_dependabot_alerts(dest),
    )


def uses_gh_settings(dest: str) -> bool:
    """Check whether a repo's .github/settings.yml is in gh-settings' format.

    Releases before gh-settings wrote one for the Settings GitHub App instead; only
    gh-settings' format has a `version: 1` line.

    Returns:
        True if gh-settings applies the file.

    """
    text = Path(dest, ".github", "settings.yml").read_text(encoding="utf-8")
    return re.search(r"(?m)^version: 1$", text) is not None


def turns_on_dependabot_alerts(dest: str) -> bool:
    """Check whether a repo's release turns on Dependabot alerts.

    Releases that do say so in .github/settings.yml's header, which the migration that
    turns them on for an existing project also reads.

    Returns:
        True if the release turns on Dependabot alerts.

    """
    text = Path(dest, ".github", "settings.yml").read_text(encoding="utf-8")
    return "vulnerability-alerts" in text


def publishes_to_ghpages(dest: str) -> bool:
    """Check whether a repo was copied with `zensical_target: GitHub Pages`.

    Returns:
        True if its copier-answers.yml records that answer.

    """
    text = Path(dest, ".config", "copier-answers.yml").read_text(encoding="utf-8")
    return re.search(r"(?m)^zensical_target: GitHub Pages$", text) is not None


def settings_homepage(dest: str) -> str:
    """Read the homepage a repo's own .github/settings.yml sets.

    Reading it, not computing it, keeps verify() right for a repo copied at any
    release, since the template has changed what it sets.

    Returns:
        The homepage, or "" if settings.yml sets none.

    """
    text = Path(dest, ".github", "settings.yml").read_text(encoding="utf-8")
    match = re.search(r'(?m)^\s+homepage:\s*"?([^"\n]*?)"?\s*$', text)
    return match[1] if match else ""


def codecov_token() -> str:
    """Read the Codecov upload token a full run needs, before it creates anything.

    A new repo has no per-repo Codecov token yet, so this needs a Codecov global upload
    token.

    Returns:
        The CODECOV_TOKEN environment variable's value.

    Raises:
        SystemExit: if CODECOV_TOKEN isn't set.

    """
    token = os.environ.get("CODECOV_TOKEN", "")
    if not token:
        runbook = docs_page_url(
            "maintaining/integration-testing/runbook-github.md", version="dev"
        )
        raise SystemExit(
            "Set CODECOV_TOKEN to your Codecov global upload token first; see Before "
            f"You Start in {runbook}."
        )
    return token


def provide_codecov_token(repo: str, token: str) -> None:
    """Set the CODECOV_TOKEN secret on `repo`.

    The value goes to `gh secret set` on stdin, never its command line, and isn't
    logged.
    """
    run(
        "gh", "secret", "set", "CODECOV_TOKEN", "--repo", repo,
        capture=True, secret=True, stdin=token,
    )  # fmt: skip


def check_coverage_upload(repo: str, run_id: str, failures: list[str]) -> None:
    """Confirm a PR Validation run uploaded coverage.xml, and Codecov accepted it.

    The upload step runs only when coverage.xml exists, and Repo A's setup PR commits a
    fixture. The step passes even when Codecov rejects the upload, since it doesn't fail
    CI on an upload error, so acceptance is read from the uploader's own log line.
    """
    step("Checking PR Validation uploads coverage.xml")
    conclusion = step_conclusion(repo, int(run_id), "Upload Coverage to Codecov")
    check(
        failures,
        "PR Validation runs the Codecov upload",
        conclusion == "success",
        f"run {run_id}'s upload step conclusion was {conclusion!r}",
    )
    log = run(
        "gh", "run", "view", run_id, "--repo", repo, "--log",
        check=False, capture=True, echo=False,
    ).stdout  # fmt: skip
    check(
        failures,
        "Codecov accepts the upload",
        "Upload queued for processing complete" in log,
        f"run {run_id}'s log has no 'Upload queued for processing complete'",
    )

    # Codecov processes an accepted upload on its own schedule. Its API answers for a
    # public repo without a token.
    report_url = (
        f"https://api.codecov.io/api/v2/github/{repo.split('/')[0]}/repos/"
        f"{repo.split('/')[1]}/report/?branch=integration-test/setup"
    )
    report = fetch_until(report_url, '"name":"README.md"', timeout=600)
    check(
        failures,
        "Codecov shows a report for the setup branch",
        '"name":"README.md"' in report,
        f"{report_url} doesn't list README.md",
    )


def provision_test_secrets(repo: str) -> None:
    """Set placeholder secrets so pipelines gated on their presence can run.

    APPRISE_URL: Monthly Maintenance's Copier Update Check requires it to exist before
    its own logic even runs (see .github/actions/require-secrets). Points at a real,
    harmless HTTPS endpoint, not a fake host, so the "Notify if Update is Available"
    step, when it does run, doesn't fail the whole workflow on an unrelated delivery
    error.
    """
    run(
        "gh",
        "secret",
        "set",
        "APPRISE_URL",
        "--repo",
        repo,
        "--body",
        "json://httpbin.org/post",
    )


def approve_pending_run(repo: str, branch: str, *, timeout: int = 60) -> None:
    """Approve a pull_request run on `branch` waiting in GitHub's action_required state.

    A push as the default GITHUB_TOKEN (github-actions[bot]) to a PR it opened or
    updated leaves that PR's pull_request runs waiting for approval in the Actions tab,
    as when Release (Auto): Prepare Release PR adds a commit to the release PR.
    Approving through the API does what a maintainer does by clicking "Approve and run
    workflow". It polls briefly, since the run may not exist yet when the push
    completes.

    Raises:
        SystemExit: if no action_required run appears on `branch` within `timeout`.

    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        runs = json.loads(
            gh_value(
                "run",
                "list",
                "--repo",
                repo,
                "--branch",
                branch,
                "--json",
                "databaseId,conclusion",
            )
            or "[]"
        )
        for r in runs:
            if r.get("conclusion") == "action_required":
                run(
                    "gh",
                    "api",
                    "-X",
                    "POST",
                    f"repos/{repo}/actions/runs/{r['databaseId']}/approve",
                )
                return
        time.sleep(3)
    raise SystemExit(
        f"Timed out waiting for an action_required run on {branch} in {repo}"
    )


def monthly_maintenance_run(
    repo: str, job: str, *, legacy: str = "", ref: str | None = None
) -> int:
    """Dispatch one of Monthly Maintenance's jobs alone, or the workflow it replaced.

    Returns:
        The run's ID.

    """
    if legacy:
        return dispatch_workflow(repo, legacy, ref=ref)
    return dispatch_workflow(repo, MONTHLY_MAINTENANCE, inputs={"job": job}, ref=ref)


def check_copier_update_check(
    repo: str,
    failures: list[str],
    *,
    expect_update_available: bool,
    ref: str | None = None,
    legacy: bool = False,
) -> None:
    """Run Monthly Maintenance's Copier Update Check job and verify it ran correctly.

    `legacy` runs the separate Copier Update Check workflow of a release before Monthly
    Maintenance instead, as Repo B has until it's updated.

    Whether it detected a pending update is read from whether the "Notify if Update is
    Available" step ran (its own `if:` is gated on that) rather than by scraping log
    text for the third-party action's own output, which isn't a contract this script
    should depend on.
    """
    on = f" on {ref}" if ref else ""
    step(f"Checking Maint (Auto): Monthly Maintenance's Copier Update Check{on}")
    run_id = monthly_maintenance_run(
        repo,
        "copier_update_check",
        legacy=LEGACY_COPIER_UPDATE_CHECK if legacy else "",
        ref=ref,
    )
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        f"Copier Update Check job succeeds{on}",
        conclusion == "success",
        conclusion,
    )
    notify_step = step_conclusion(repo, run_id, "Notify if Update is Available")
    # Whether the step ran (its `if:` checks update_available), not whether delivery
    # succeeded, so a failed notification doesn't look like "no update detected".
    detected_available = notify_step not in (None, "skipped")
    check(
        failures,
        "Copier Update Check reports "
        + (
            "an update is available"
            if expect_update_available
            else "no update available"
        )
        + on,
        detected_available == expect_update_available,
        f"'Notify if Update is Available' step conclusion was {notify_step!r}",
    )
    if expect_update_available:
        check(
            failures,
            f"Notify if Update is Available sends its notification{on}",
            notify_step == "success",
            f"its conclusion was {notify_step!r}",
        )


def check_noop_update(dest: str, vcs_ref: str, failures: list[str]) -> None:
    """Run `copier update` against an already-current repo and confirm it's a no-op.

    `--defaults` is safe here: nothing changed since this repo was copied, so no
    template diff can add a question for it to answer silently, as it could for Repo B.

    `vcs_ref` must match what `create()` used. Without `--vcs-ref`, `copier update`
    targets the latest release tag, not HEAD. When main has commits past the last
    release, as it normally does, that's earlier than the version this repo was created
    at, and copier can't update backward.
    """
    step("Checking `copier update` is a no-op on an already-current repo")
    run(
        "copier",
        "update",
        "--answers-file",
        ".config/copier-answers.yml",
        "--skip-answered",
        "--trust",
        "--defaults",
        f"--vcs-ref={vcs_ref}",
        cwd=dest,
    )
    status = run("git", "status", "--porcelain", capture=True, cwd=dest)
    check(
        failures,
        "no-op `copier update` makes no changes",
        not status.stdout.strip(),
        status.stdout.strip(),
    )
    if status.stdout.strip():
        # Put the clone back as it was, conflicts included, so the checks after this one
        # still run.
        run("git", "reset", "--hard", "HEAD", cwd=dest)
        run("git", "clean", "-fd", cwd=dest)


def step_log(repo: str, run_id: int, step_name: str) -> str:
    """Return one named step's log lines from a finished run, across its jobs.

    `gh run view --log` prefixes each line with its job's and step's names, separated
    by tabs.

    Returns:
        The step's lines, joined; "" if no step by that name logged anything.

    """
    log = run(
        "gh", "run", "view", str(run_id), "--repo", repo, "--log",
        check=False, capture=True, echo=False,
    )  # fmt: skip
    lines = (line.split("\t", 2) for line in log.stdout.splitlines())
    return "\n".join(
        parts[2] for parts in lines if len(parts) == 3 and parts[1] == step_name
    )


def check_broken_link_fails(repo: str, dest: str, failures: list[str]) -> None:
    """Run the Repo Health Check on a branch with a broken link; confirm it names it."""
    step("Checking a broken link fails Monthly Maintenance's Repo Health Check")
    branch = push_broken_link(dest)
    run_id = monthly_maintenance_run(repo, "repo_health_check", ref=branch)
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        "Repo Health Check job fails on a broken link",
        conclusion == "failure",
        conclusion,
    )
    check(
        failures,
        "Repo Health Check names the broken link",
        BROKEN_LINK_URL in step_log(repo, run_id, "Check for Broken Links"),
        f"the Check for Broken Links step's log doesn't name {BROKEN_LINK_URL}",
    )
    run("git", "checkout", "main", cwd=dest)
    run("git", "push", "origin", "--delete", branch, cwd=dest)


def check_repo_health_check(repo: str, failures: list[str]) -> None:
    """Run Monthly Maintenance's Repo Health Check job and confirm it completes clean.

    workflow-keepalive is gated `if: github.event_name == 'schedule'`, so a manual
    dispatch here only exercises the link check and the tool vulnerability audit;
    the overall run conclusion covers both.
    """
    step("Checking Maint (Auto): Monthly Maintenance's Repo Health Check")
    run_id = monthly_maintenance_run(repo, "repo_health_check")
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        "Repo Health Check job succeeds",
        conclusion == "success",
        conclusion,
    )


def check_abandoned_dependencies(repo: str, failures: list[str]) -> None:
    """Run Monthly Maintenance's Abandoned Dependencies job and check its issue.

    Repo A's setup PR pinned a package whose GitHub repository is archived, so the
    job opens an issue naming that repository.
    """
    step("Checking Maint (Auto): Monthly Maintenance's Abandoned Dependencies")
    run_id = monthly_maintenance_run(repo, "abandoned_dependencies")
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        "Abandoned Dependencies job succeeds",
        conclusion == "success",
        conclusion,
    )
    # Issues take the bot's login as author; the app/ form matches only PRs.
    titles = gh_value(
        "issue", "list", "--repo", repo, "--state", "open",
        "--author", "github-actions[bot]", "--json", "title", "--jq", ".[].title",
    )  # fmt: skip
    check(
        failures,
        f"Abandoned Dependencies opens an issue for {ABANDONED_REPO}",
        any(ABANDONED_REPO in title for title in titles.splitlines()),
        f"open issues: {titles.splitlines()}",
    )


def poll(fetch: Callable[[], object], done: Callable[[object], bool], *, timeout: int):
    """Call `fetch` every 20 seconds until `done` accepts its result or time runs out.

    For what an app outside the repo's CI, such as Renovate, does on its own cadence.

    Returns:
        The last result `fetch` returned.

    """
    deadline = time.time() + timeout
    result = fetch()
    while not done(result) and time.time() < deadline:
        time.sleep(20)
        result = fetch()
    return result


def app_prs(repo: str, app: str) -> list[dict]:
    """Return the open PRs a GitHub App opened in `repo`.

    Returns:
        Each PR's number, title, and head branch.

    """
    return json.loads(
        gh_value(
            "pr", "list", "--repo", repo, "--author", f"app/{app}", "--state", "open",
            "--json", "number,title,headRefName",
            echo=False,
        )
        or "[]"
    )  # fmt: skip


def pr_head(repo: str, number: int) -> dict:
    """Return a PR's head commit.

    Returns:
        The commit as `gh pr view --json commits` gives it: its oid, messageHeadline,
        and authors.

    """
    commits = json.loads(
        gh_value(
            "pr", "view", str(number), "--repo", repo, "--json", "commits",
            echo=False,
        )
        or "{}"
    ).get("commits", [])  # fmt: skip
    return commits[-1] if commits else {}


def required_check(repo: str, number: int, run_id: int) -> dict:
    """Return the PR's required check from one run, once it reports, or {}.

    Returns:
        The check as `gh pr view --json statusCheckRollup` gives it.

    """

    def fetch() -> dict:
        rollup = json.loads(
            gh_value(
                "pr", "view", str(number), "--repo", repo,
                "--json", "statusCheckRollup",
                echo=False,
            )
            or "{}"
        ).get("statusCheckRollup", [])  # fmt: skip
        return next(
            (
                c
                for c in rollup
                if c.get("name") == REQUIRED_CHECK
                and f"/runs/{run_id}/" in (c.get("detailsUrl") or "")
                and c.get("status") == "COMPLETED"
            ),
            {},
        )

    return poll(fetch, bool, timeout=120)


def check_renovate_pr(
    repo: str, pr: dict, label: str, failures: list[str], *, relocks: bool
) -> int | None:
    """Check that a Renovate PR's head passes PR Validation, after any relock.

    Maint (Auto): Relock mise on Renovate Branches runs on each Renovate push. When the
    push leaves the lockfiles stale, it commits a relock and approves the pull_request
    run of PR Validation that GitHub holds on a GITHUB_TOKEN push. Either way, the
    pull_request run on the PR's head commit has to pass and report the check the merge
    requires. `relocks` says whether Renovate's own commit is known to leave the
    lockfiles stale, as a bump only a custom regex manager tracks does.

    Returns:
        The ID of PR Validation's run on the PR's head commit, or None.

    """
    branch = pr["headRefName"]

    def relock_run() -> str:
        return gh_value(
            "run", "list", "--repo", repo, "--workflow", RELOCK_WORKFLOW,
            "--branch", branch, "--limit", "1", "--json", "databaseId",
            "--jq", ".[0].databaseId // \"\"",
            echo=False,
        )  # fmt: skip

    relock_id = poll(relock_run, bool, timeout=300)
    if not relock_id:
        check(failures, f"the relock workflow runs on Renovate's {label} PR", False)
        return None
    conclusion = wait_for_run(repo, int(relock_id))
    check(
        failures,
        f"the relock workflow succeeds on Renovate's {label} PR",
        conclusion == "success",
        conclusion,
    )
    head = pr_head(repo, pr["number"])
    if relocks:
        authors = [a.get("login") for a in head.get("authors", [])]
        check(
            failures,
            f"the relock workflow commits relocked files to Renovate's {label} PR",
            head.get("messageHeadline") == RELOCK_COMMIT,
            f"head commit: {head.get('messageHeadline')!r} by {authors}",
        )

    # A run GitHub still holds at action_required hasn't been approved yet.
    not_held = '[.[] | select(.conclusion != "action_required")][0].databaseId // ""'

    def validation_run() -> str:
        return gh_value(
            "run", "list", "--repo", repo, "--workflow", "test-auto-prvalidation.yml",
            "--branch", branch, "--commit", head.get("oid", ""), "--event",
            "pull_request", "--limit", "10", "--json", "databaseId,conclusion",
            "--jq", not_held,
            echo=False,
        )  # fmt: skip

    run_id = poll(validation_run, bool, timeout=300)
    if not run_id:
        check(failures, f"PR Validation runs on Renovate's {label} PR", False, "no run")
        return None
    conclusion = wait_for_run(repo, int(run_id))
    check(
        failures,
        f"PR Validation passes on Renovate's {label} PR",
        conclusion == "success",
        conclusion,
    )
    status = required_check(repo, pr["number"], int(run_id))
    check(
        failures,
        f"that run reports the {REQUIRED_CHECK!r} check on Renovate's {label} PR",
        status.get("conclusion") == "SUCCESS",
        f"the PR's {REQUIRED_CHECK!r} check from run {run_id}: {status!r}",
    )
    log = run(
        "gh", "run", "view", str(run_id), "--repo", repo, "--log",
        check=False, capture=True, echo=False,
    ).stdout  # fmt: skip
    check(
        failures,
        f"PR Validation installs mise --locked on Renovate's {label} PR",
        MISE_ACTION_LOCKED_MESSAGE in log,
        f"run {run_id}'s log doesn't say so",
    )
    return int(run_id)


def check_renovate_app(repo: str, failures: list[str]) -> None:
    """Check what the Renovate GitHub App does once Repo A's setup lifts its schedule.

    Renovate runs outside the repo's CI, on its own cadence; it usually answers within a
    few minutes. Repo A's setup merge pinned an old typos, an old extra in copier's
    `with` list, a vulnerable jinja2, and an abandoned pytest-runner.
    """
    step("Checking the Renovate GitHub App")

    def dashboard() -> str:
        return gh_value(
            "issue", "list", "--repo", repo, "--author", "app/renovate",
            "--search", "Dependency Dashboard in:title", "--json", "body",
            "--jq", ".[0].body // \"\"",
            echo=False,
        )  # fmt: skip

    def abandoned(body: str) -> str:
        section = body.partition("## Abandoned Dependencies")[2]
        return section.partition("\n## ")[0]

    body = poll(dashboard, lambda b: ABANDONED_PACKAGE in abandoned(b), timeout=1200)
    check(failures, "Renovate opens a Dependency Dashboard issue", bool(body))
    check(
        failures,
        f"the Dependency Dashboard lists {ABANDONED_PACKAGE} as abandoned",
        ABANDONED_PACKAGE in abandoned(body),
        "its Abandoned Dependencies section doesn't name it",
    )
    pinned = gh_value(
        "issue", "list", "--repo", repo, "--author", "app/renovate",
        "--search", "Dependency Dashboard in:title", "--json", "isPinned",
        "--jq", ".[0].isPinned // false",
        echo=False,
    )  # fmt: skip
    check(failures, "Renovate pins the Dependency Dashboard issue", pinned == "true")

    def wanted(prs: list[dict]) -> tuple[dict | None, dict | None, dict | None]:
        typos = next((p for p in prs if "typos" in p["title"].lower()), None)
        extra = next((p for p in prs if OLD_EXTRA_PACKAGE in p["title"].lower()), None)
        security = next(
            (
                p
                for p in prs
                if VULNERABLE_PACKAGE in p["title"].lower()
                and p["title"].endswith("[security]")
            ),
            None,
        )
        return typos, extra, security

    prs = poll(
        lambda: app_prs(repo, "renovate"), lambda p: all(wanted(p)), timeout=1200
    )
    typos, extra, security = wanted(prs)
    titles = [p["title"] for p in prs]
    check(failures, "Renovate opens a PR bumping typos", bool(typos), f"PRs: {titles}")
    check(
        failures,
        f"Renovate opens a PR bumping {OLD_EXTRA_PACKAGE}",
        bool(extra),
        f"PRs: {titles}",
    )
    check(
        failures,
        f"Renovate opens a [security] PR fixing {VULNERABLE_PACKAGE}",
        bool(security),
        f"PRs: {titles}",
    )
    if extra:
        check_renovate_pr(repo, extra, OLD_EXTRA_PACKAGE, failures, relocks=True)
    if not typos:
        return
    run_id = check_renovate_pr(repo, typos, "typos", failures, relocks=False)
    if not run_id:
        return
    check(
        failures,
        "Renovate's typos PR runs prek on every file",
        PREK_ALL_FILES_MESSAGE in step_log(repo, run_id, "Run Prek Tests"),
        f"run {run_id}'s Run Prek Tests log doesn't say so",
    )
    title_check = step_conclusion(
        repo, run_id, "Check PR Title is a Conventional Commit"
    )
    check(
        failures,
        "Renovate's typos PR skips the PR title check",
        title_check == "skipped",
        f"its conclusion was {title_check!r}",
    )


# The contributions the template credits the author for on first copy.
AUTHOR_CONTRIBUTIONS = {"code", "maintenance", "doc", "infra", "test"}


def check_all_contributors(
    repo: str, dest: str, login: str, failures: list[str]
) -> None:
    """Check the author's All Contributors credit, then that the bot answers a comment.

    Asks the bot, on the Template Setup Checklist issue, to add a contribution the
    template doesn't credit, so its PR has something to add.
    """
    step("Checking All Contributors")
    run("git", "checkout", "main", cwd=dest)
    run("git", "pull", cwd=dest)
    rc = json.loads(Path(dest, ".all-contributorsrc").read_text(encoding="utf-8"))
    credited = next(
        (c for c in rc.get("contributors") or [] if c.get("login") == login), {}
    )
    check(
        failures,
        "All Contributors credits the author for code, maintenance, docs, infra, tests",
        set(credited.get("contributions") or []) == AUTHOR_CONTRIBUTIONS,
        f"{login}'s contributions: {credited.get('contributions')}",
    )
    readme = Path(dest, "README.md").read_text(encoding="utf-8")
    contributors = readme.partition("ALL-CONTRIBUTORS-LIST:START")[2]
    check(
        failures,
        "README.md's Contributors section credits the author",
        f"https://github.com/{login}" in contributors,
        "the Contributors section doesn't link the author",
    )
    issue = gh_value(
        "issue", "list", "--repo", repo,
        "--search", "Template Setup Checklist in:title",
        "--json", "number", "--jq", ".[0].number // \"\"",
    )  # fmt: skip
    if not issue:
        check(failures, "the Template Setup Checklist issue exists", False)
        return
    run(
        "gh", "issue", "comment", issue, "--repo", repo,
        "--body", f"@all-contributors please add @{login} for ideas",
    )  # fmt: skip

    def ideas_pr(prs: list[dict]) -> bool:
        return any("ideas" in p["title"].lower() for p in prs)

    prs = poll(lambda: app_prs(repo, "allcontributors"), ideas_pr, timeout=600)
    check(
        failures,
        "the All Contributors bot opens a PR for a comment",
        ideas_pr(prs),
        f"its open PRs: {[p['title'] for p in prs]}",
    )


def assert_pr_blocked(repo: str, pr_url: str, reason: str, failures: list[str]) -> str:
    """Poll a PR's checks to completion, then assert they failed and merge is blocked.

    Returns:
        The PR number, so the caller can close it afterward.

    """
    pr_number = pr_url.rstrip("/").rsplit("/", 1)[-1]
    rollup: list[dict] = []
    for _ in range(24):
        rollup = json.loads(
            gh_value(
                "pr", "view", pr_number, "--repo", repo, "--json", "statusCheckRollup"
            )
        )["statusCheckRollup"]
        if rollup and all(c.get("status") == "COMPLETED" for c in rollup):
            break
        time.sleep(10)
    check(
        failures,
        f"PR Validation fails on {reason}",
        any(c.get("conclusion") == "FAILURE" for c in rollup),
        f"statusCheckRollup={rollup!r}",
    )
    mergeable_state = gh_value(
        "pr",
        "view",
        pr_number,
        "--repo",
        repo,
        "--json",
        "mergeStateStatus",
        "-q",
        ".mergeStateStatus",
    )
    check(
        failures,
        f"branch protection blocks merging a PR with {reason}",
        mergeable_state in ("BLOCKED", "DIRTY", "BEHIND"),
        f"mergeStateStatus={mergeable_state!r}",
    )
    return pr_number


def check_bad_title_blocks_merge(repo: str, dest: str, failures: list[str]) -> None:
    """Open a PR with a non-Conventional-Commit title and confirm it's blocked."""
    step("Checking a bad-title PR fails Test (Auto): PR Validation")
    run("git", "checkout", "main", cwd=dest)
    branch = "integration-test/bad-title"
    run("git", "switch", "-c", branch, cwd=dest)
    Path(dest, "INTEGRATION_TEST_BAD_TITLE.md").write_text(
        SCRATCH_FILE_CONTENT, newline="\n"
    )
    run("git", "add", "-A", cwd=dest)
    title = "this title is not a conventional commit"
    # Deliberately bad: the clone's prek hooks would reject it locally, and it has to
    # reach the server-side check this tests.
    run("git", "commit", "--no-verify", "-m", title, cwd=dest)
    run("git", "push", "-u", "origin", branch, cwd=dest)
    pr_url = gh_value(
        "pr",
        "create",
        "--repo",
        repo,
        "--head",
        branch,
        "--base",
        "main",
        "--title",
        title,
        "--body",
        "Integration test: expects PR Validation to fail on the title.",
    )
    pr_number = assert_pr_blocked(repo, pr_url, "a bad PR title", failures)
    run("gh", "pr", "close", pr_number, "--repo", repo, "--delete-branch")


def check_failing_tests_block_merge(repo: str, dest: str, failures: list[str]) -> None:
    """Open a PR with a deliberately failing test and confirm it's blocked."""
    step("Checking a PR with a failing test fails Test (Auto): PR Validation")
    run("git", "checkout", "main", cwd=dest)
    branch = "integration-test/failing-test"
    run("git", "switch", "-c", branch, cwd=dest)
    Path(dest, "tests", "test_integration_test_deliberate_failure.py").write_text(
        "def test_deliberately_fails():\n"
        '    assert False, "integration test: deliberate failure"\n',
        newline="\n",
    )
    run("git", "add", "-A", cwd=dest)
    title = "test: deliberately failing test for integration test"
    # Deliberately bad: the clone's prek hooks would reject it locally, and it has to
    # reach the server-side check this tests.
    run("git", "commit", "--no-verify", "-m", title, cwd=dest)
    run("git", "push", "-u", "origin", branch, cwd=dest)
    pr_url = gh_value(
        "pr",
        "create",
        "--repo",
        repo,
        "--head",
        branch,
        "--base",
        "main",
        "--title",
        title,
        "--body",
        "Integration test: expects PR Validation to fail on the test suite.",
    )
    pr_number = assert_pr_blocked(repo, pr_url, "a failing test suite", failures)
    run("gh", "pr", "close", pr_number, "--repo", repo, "--delete-branch")


def knope_release_pr_title(repo: str) -> str | None:
    """Look up the open knope/release PR's title, if one is open.

    The title (e.g. "chore: prepare release 0.0.1") encodes the version knope
    computed; unlike the PR's head commit SHA, it doesn't change just because
    `autoupdate-knope-pr` recreates the branch from a fresh main HEAD every run, so
    it's the right signal for "did this merge change what's proposed."

    Returns:
        The PR title, or None if no such PR is currently open.

    """
    prs = json.loads(
        gh_value(
            "pr",
            "list",
            "--repo",
            repo,
            "--head",
            "knope/release",
            "--state",
            "open",
            "--json",
            "title",
        )
        or "[]"
    )
    return prs[0]["title"] if prs else None


def check_release_flow(repo: str, dest: str, failures: list[str]) -> None:
    """Exercise the real release flow: a no-op merge, then a real release and tag."""
    step("Checking Release (Auto): Prepare/Publish Release")

    # Absorb any copy-time churn on the release PR (the first runs after copy may each
    # touch it) with a throwaway merge before testing that a docs-only merge is a true
    # no-op; otherwise that churn gets misattributed to the commit under test.
    prepare_before = latest_run_id(
        repo, "release-auto-preparereleasepr.yml", event="push"
    )
    open_pr_wait_and_merge(
        repo,
        dest,
        "integration-test/warmup",
        "chore: integration test warmup commit",
        "INTEGRATION_TEST_WARMUP.md",
    )
    warmup_run_id = wait_for_new_run(
        repo, "release-auto-preparereleasepr.yml", prepare_before, event="push"
    )
    wait_for_run(repo, warmup_run_id)

    # A release PR may already be open here (e.g. the bootstrap-time v0.1.0 one), so
    # "no PR is open" isn't the right no-op signal; what matters is that a
    # docs-only merge doesn't change what version it proposes.
    docs_noop_before = knope_release_pr_title(repo)
    prepare_before = latest_run_id(
        repo, "release-auto-preparereleasepr.yml", event="push"
    )
    open_pr_wait_and_merge(
        repo,
        dest,
        "integration-test/docs-noop",
        "docs: integration test no-op commit",
        "INTEGRATION_TEST_DOCS.md",
    )
    run_id = wait_for_new_run(
        repo, "release-auto-preparereleasepr.yml", prepare_before, event="push"
    )
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        "a docs-only merge keeps the release workflow green",
        conclusion == "success",
        conclusion,
    )
    docs_noop_after = knope_release_pr_title(repo)
    check(
        failures,
        "a docs-only merge doesn't change the release PR's proposed version",
        docs_noop_after == docs_noop_before,
        f"before={docs_noop_before!r}, after={docs_noop_after!r}",
    )

    prepare_before = latest_run_id(
        repo, "release-auto-preparereleasepr.yml", event="push"
    )
    open_pr_wait_and_merge(
        repo,
        dest,
        "integration-test/feat",
        "feat: integration test feature",
        "INTEGRATION_TEST_FEAT.md",
    )
    run_id = wait_for_new_run(
        repo, "release-auto-preparereleasepr.yml", prepare_before, event="push"
    )
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        "a feat merge's release workflow succeeds",
        conclusion == "success",
        conclusion,
    )
    release_prs = json.loads(
        gh_value(
            "pr",
            "list",
            "--repo",
            repo,
            "--head",
            "knope/release",
            "--state",
            "open",
            "--json",
            "number,title",
        )
        or "[]"
    )
    check(failures, "a feat commit opens a release PR", bool(release_prs))
    if not release_prs:
        return
    pr_number, pr_title = release_prs[0]["number"], release_prs[0]["title"]
    check(
        failures,
        "release PR title looks like a version bump",
        bool(re.search(r"prepare release v?\d+\.\d+\.\d+", pr_title)),
        pr_title,
    )

    before_tags = list_tags(repo)
    publish_before = latest_run_id(
        repo, "release-auto-publishrelease.yml", event="pull_request"
    )
    zensical_before = latest_run_id(
        repo, "docs-auto-zensical.yml", event="workflow_dispatch"
    )
    approve_pending_run(repo, "knope/release")
    wait_for_pr_checks(repo, str(pr_number))
    merge_pr(repo, str(pr_number))
    run("git", "pull", cwd=dest)
    publish_run_id = wait_for_new_run(
        repo, "release-auto-publishrelease.yml", publish_before, event="pull_request"
    )
    conclusion = wait_for_run(repo, publish_run_id)
    check(
        failures,
        "merging the release PR publishes successfully",
        conclusion == "success",
        conclusion,
    )
    new_tags = list_tags(repo) - before_tags
    check(
        failures,
        "merging the release PR creates a new tag",
        bool(new_tags),
        f"before={before_tags}",
    )
    if new_tags:
        release_view = run(
            "gh",
            "release",
            "view",
            sorted(new_tags)[-1],
            "--repo",
            repo,
            check=False,
            capture=True,
        )
        check(
            failures,
            "a GitHub Release exists for the new tag",
            release_view.returncode == 0,
        )

        # Publish Release dispatches docs-auto-zensical.yml with the new tag (it
        # publishes the "latest" Pages docs alias): a release made with GITHUB_TOKEN
        # fires no `release` event. Wait for that run here so check_repo_health_check(),
        # which runs later, isn't racing a Pages deployment that hasn't happened yet.
        zensical_run_id = wait_for_new_run(
            repo, "docs-auto-zensical.yml", zensical_before, event="workflow_dispatch"
        )
        conclusion = wait_for_run(repo, zensical_run_id)
        check(
            failures,
            "publishing a release triggers the Pages docs deploy",
            conclusion == "success",
            conclusion,
        )


def check_setup_links_and_images(
    repo: str, dest: str, source: str, failures: list[str]
) -> None:
    """Check the setup checklist issue's links open and README.md's images load.

    Whether each checklist item applies, and how the badges look, stay in the runbook.
    """
    step("Checking the setup checklist's links and README.md's images")
    body = gh_value(
        "issue", "list", "--repo", repo,
        "--search", "Template Setup Checklist in:title",
        "--json", "body", "--jq", ".[0].body // \"\"",
        echo=False,
    )  # fmt: skip
    urls = links(body)
    problems = broken_links(urls, template_docs_root(source))
    check(
        failures,
        "every link in the setup checklist opens",
        bool(urls) and not problems,
        f"links: {urls}; broken: {problems}",
    )
    run("git", "checkout", "main", cwd=dest)
    run("git", "pull", cwd=dest)
    problems = broken_images(Path(dest, "README.md"))
    check(
        failures,
        "every image in README.md loads",
        not problems,
        f"broken: {problems}",
    )


def check_docs_publish(repo: str, dest: str, failures: list[str]) -> None:
    """Merge a docs change, then check the Pages site's dev version and versions.

    Runs after check_release_flow(), whose release deployed the `latest` alias and
    made it the site's default.
    """
    step("Checking a docs change publishes to the GitHub Pages docs site")
    before = latest_run_id(repo, "docs-auto-zensical.yml", event="push")
    open_pr_wait_and_merge(
        repo,
        dest,
        DOCS_CHANGE_BRANCH,
        "docs: integration test docs change",
        edit=add_docs_change,
    )
    run_id = wait_for_new_run(
        repo, "docs-auto-zensical.yml", before, event="push", timeout=180
    )
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        "a docs merge deploys the docs site",
        conclusion == "success",
        conclusion,
    )
    site = gh_value("api", f"repos/{repo}/pages", "-q", ".html_url").rstrip("/") + "/"
    check(
        failures,
        "the site's dev version shows the docs change",
        DOCS_CHANGE_TEXT in fetch_until(f"{site}dev/", DOCS_CHANGE_TEXT),
        f"{site}dev/ doesn't contain {DOCS_CHANGE_TEXT!r}",
    )
    releases = sorted(
        (tag for tag in list_tags(repo) if re.fullmatch(r"v\d+\.\d+\.\d+", tag)),
        key=lambda tag: tuple(int(part) for part in tag[1:].split(".")),
    )
    try:
        versions = json.loads(fetch_text(f"{site}versions.json") or "[]")
    except json.JSONDecodeError:
        versions = []
    latest = next(
        (v.get("version") for v in versions if "latest" in (v.get("aliases") or [])),
        None,
    )
    check(
        failures,
        "the version selector's latest is the newest release",
        bool(releases) and latest == releases[-1],
        f"latest is {latest!r}; releases: {releases}",
    )
    check(
        failures,
        "the site root serves latest",
        "latest/" in fetch_text(site),
        f"{site} doesn't redirect to latest/",
    )


def check_prerelease_flow(repo: str, dest: str, failures: list[str]) -> None:
    """Exercise Prepare Release PR's prerelease runs; a label, a dup, a new label."""
    step("Checking Release (Auto): Prepare Release PR's prerelease runs")

    # PrepareRelease refuses to run with nothing to bump; without a real commit
    # since the last release, every dispatch below would fail with knope's own
    # "No packages are ready to release", not the behavior this is meant to check.
    open_pr_wait_and_merge(
        repo,
        dest,
        "integration-test/prerelease-fix",
        "fix: integration test prerelease commit",
        "INTEGRATION_TEST_PRERELEASE.md",
    )

    before = list_tags(repo)
    run_id = dispatch_workflow(
        repo, "release-auto-preparereleasepr.yml", inputs={"label": "alpha"}
    )
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        "dispatching an alpha prerelease succeeds",
        conclusion == "success",
        conclusion,
    )
    after_alpha = list_tags(repo)
    new_alpha = after_alpha - before
    check(
        failures,
        "an alpha prerelease creates a matching tag",
        any(re.search(r"-alpha\.\d+$", t) for t in new_alpha),
        f"new tags: {new_alpha}",
    )

    run_id = dispatch_workflow(
        repo, "release-auto-preparereleasepr.yml", inputs={"label": "alpha"}
    )
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        "re-dispatching the same label at the same commit is blocked",
        conclusion == "failure",
        conclusion,
    )

    run_id = dispatch_workflow(
        repo, "release-auto-preparereleasepr.yml", inputs={"label": "beta"}
    )
    conclusion = wait_for_run(repo, run_id)
    check(
        failures,
        "dispatching a different label at the same commit succeeds",
        conclusion == "success",
        conclusion,
    )
    new_beta = list_tags(repo) - after_alpha
    check(
        failures,
        "a beta prerelease creates a matching tag",
        any(re.search(r"-beta\.\d+$", t) for t in new_beta),
        f"new tags: {new_beta}",
    )


def check_post_update(repo: str, dest: str, failures: list[str]) -> None:
    """Verify Repo B's state after a human has updated it to HEAD.

    This is the second entry point (`--verify-update`): the update itself happens by
    hand, on your own schedule, so this script can't chain straight from creating the
    repo into checking it; see main()'s own docstring.
    """
    step(f"Checking {repo}'s update applied cleanly")
    run("git", "fetch", cwd=dest)
    log = run(
        "git", "log", "--oneline", "-10", "origin/main", capture=True, cwd=dest
    ).stdout
    check(
        failures,
        "git log shows a copier update commit",
        "copier update" in log.lower(),
        log,
    )
    # Copier's own update conflicts come from `git merge-file`, so they use the same
    # markers as any other git conflict; one grep catches both.
    grep = run(
        "git",
        "grep",
        "-lE",
        r"^<{7} |^={7}$|^>{7} ",
        "origin/main",
        "--",
        cwd=dest,
        check=False,
        capture=True,
    )
    check(
        failures,
        "no leftover conflict markers on main",
        grep.returncode != 0,
        grep.stdout,
    )

    run("git", "checkout", "main", cwd=dest)
    run("git", "pull", cwd=dest)
    # The runbook has you run `mise run sync-repo-settings` once the update merges, as
    # the upgrade guide does: copy tasks don't run on update.
    report_settings_checks(
        repo,
        settings_homepage(dest),
        failures,
        zensical_ghpages=publishes_to_ghpages(dest),
        dependabot_alerts=turns_on_dependabot_alerts(dest),
    )
    branch = "integration-test/post-update-check"
    run("git", "switch", "-c", branch, cwd=dest)
    Path(dest, "INTEGRATION_TEST_POST_UPDATE.md").write_text(
        SCRATCH_FILE_CONTENT, newline="\n"
    )
    run("git", "add", "-A", cwd=dest)
    title = "chore: integration test post-update check"
    run("git", "commit", "-m", title, cwd=dest)
    run("git", "push", "-u", "origin", branch, cwd=dest)
    pr_url = gh_value(
        "pr",
        "create",
        "--repo",
        repo,
        "--head",
        branch,
        "--base",
        "main",
        "--title",
        title,
        "--body",
        "Integration test: confirms PR Validation still works after `copier update`.",
    )
    pr_number = pr_url.rstrip("/").rsplit("/", 1)[-1]
    rollup: list[dict] = []
    for _ in range(24):
        rollup = json.loads(
            gh_value(
                "pr", "view", pr_number, "--repo", repo, "--json", "statusCheckRollup"
            )
        )["statusCheckRollup"]
        if rollup and all(c.get("status") == "COMPLETED" for c in rollup):
            break
        time.sleep(10)
    check(
        failures,
        "PR Validation still triggers and passes after the update",
        bool(rollup) and all(c.get("conclusion") == "SUCCESS" for c in rollup),
        f"statusCheckRollup={rollup!r}",
    )
    merge_pr(repo, pr_number)


def cleanup(owner: str, repo_prefix: str, *, yes: bool) -> None:
    """Delete every test repo main() created under `owner`, and its local clone.

    It finds them by name, so it covers runs that stopped partway, such as when the
    machine slept, as well as finished ones. Deleting a GitHub repo removes its
    workflows too. It lists everything, then asks before deleting anything.

    Raises:
        SystemExit: if the gh token lacks the delete_repo scope, or a local
            clone can't be deleted.

    """
    pattern = test_repo_pattern(repo_prefix)
    repos = json.loads(
        gh_value("repo", "list", owner, "--limit", "1000", "--json", "name")
    )
    names = sorted(r["name"] for r in repos if pattern.fullmatch(r["name"]))
    clones = local_clones(pattern, "github.com")
    if not names and not clones:
        say(f"No integration-test repos under {owner}, and no local clones.")
        return
    say("Integration-test repos and local clones to delete:")
    for name in names:
        say(f"  {owner}/{name}")
    for clone in clones:
        say(f"  {clone}")
    if names:
        status = run("gh", "auth", "status", check=False, capture=True)
        if "'delete_repo'" not in status.stdout + status.stderr:
            raise SystemExit(
                "Deleting repos needs the delete_repo scope. Add it with "
                "`gh auth refresh -h github.com -s delete_repo`, then rerun."
            )
    if not confirm(
        f"Delete these {len(names)} repo(s) and {len(clones)} local clone(s)?", yes=yes
    ):
        say("Nothing deleted.")
        return
    for name in names:
        run("gh", "repo", "delete", f"{owner}/{name}", "--yes")
    deleted = remove_clones(clones)
    say(f"Deleted {len(names)} repo(s) and {deleted} local clone(s).")
    if deleted < len(clones):
        raise SystemExit(1)


def verify_update_target(args: argparse.Namespace) -> tuple[str, str]:
    """Resolve the Repo B that `--verify-update` checks: the one named, or the newest.

    Returns:
        Repo B's `owner/name`, and its local clone's path.

    Raises:
        SystemExit: if REPO comes without --local-path, there's nothing to find Repo B
            by, or its clone's origin isn't a GitHub repo.

    """
    repo, local_path = args.verify_update, args.local_path
    if repo:
        if not local_path:
            raise SystemExit("--verify-update REPO requires --local-path too.")
        return repo, local_path
    if not local_path and not args.repo_prefix:
        raise SystemExit("--verify-update without REPO requires --repo-prefix.")
    local_path, origin = repo_b_clone(args.repo_prefix, "github.com", local_path)
    match = re.search(r"github\.com[/:]([^/]+/[^/]+?)(?:\.git)?/?$", origin)
    if not match:
        raise SystemExit(f"Can't read a GitHub repo from {origin}.")
    say(f"Verifying Repo B: {match.group(1)}, cloned at {local_path}")
    return match.group(1), local_path


def main() -> None:
    """Create and verify two throwaway repos, each covering a different scenario.

    Both run every time, at HEAD, to verify a release candidate on main before a
    release. Repo A is a `copier copy` with `zensical_target: GitHub Pages` and
    `code_coverage` on, and every automated check runs against it. Repo B is a copy at
    the last stable tag with `zensical_target: docs-site Directory in Repo` and
    `code_coverage` off, for you to update to HEAD as the runbook's Repo B section says.
    That's manual on purpose: running the command a real user runs, prompts included,
    is how a new question's prompt gets seen as they'll see it. Both repos stay for
    inspection.

    After updating Repo B, rerun this script with `--verify-update` (or `mise run
    integration-test-verify-update-gh`) to check the update; see the "Repo B" section
    of the GitHub runbook.

    Raises:
        SystemExit: if required arguments are missing, or if any automated check
            failed (after printing every check's result; see check()).

    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", help="Copier template source URL")
    parser.add_argument("--repo-prefix", help="This repo's own name")
    parser.add_argument(
        "--owner",
        default=os.environ.get("usage_owner"),
        help=(
            "User or organization to create test repos under, and for --cleanup to "
            "delete them from. Defaults to the account gh is logged in as."
        ),
    )
    parser.add_argument(
        "--leaf",
        action="store_true",
        help="The source is a leaf template, whose projects can't be templates.",
    )
    # `mise run integration-test-verify-update-gh` passes a bare --verify-update, and
    # its --repo flag, if given, as usage_repo.
    parser.add_argument(
        "--verify-update",
        metavar="REPO",
        nargs="?",
        const=os.environ.get("usage_repo", ""),
        help=(
            "Skip creating repos; instead verify REPO (owner/name) after you've "
            "updated it to HEAD yourself. Without REPO, it's read from --local-path's "
            "origin, and without that, from the newest Repo B clone, which needs "
            "--repo-prefix."
        ),
    )
    parser.add_argument(
        "--local-path",
        default=os.environ.get("usage_local_path"),
        help="Local clone path for --verify-update (printed when Repo B was created).",
    )
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help=(
            "Skip creating repos; instead delete every test repo a run made (finished "
            "or not), after confirming. Requires --repo-prefix."
        ),
    )
    parser.add_argument(
        "--yes", action="store_true", help="Don't ask before --cleanup deletes."
    )
    args = parser.parse_args()
    log_dir = start_log("github")
    say(f"Logging this run to {log_dir}")

    check_gh_installed()
    check_scopes()

    if args.cleanup:
        if not args.repo_prefix:
            raise SystemExit("--cleanup requires --repo-prefix.")
        cleanup(
            args.owner or gh_value("api", "user", "--jq", ".login"),
            args.repo_prefix,
            yes=args.yes,
        )
        return

    if args.verify_update is not None:
        repo, local_path = verify_update_target(args)
        update_failures: list[str] = []
        check_post_update(repo, local_path, update_failures)
        summary(
            [
                RepoResult(
                    "Repo B",
                    repo,
                    local_path,
                    update_failures,
                    url=f"https://github.com/{repo}",
                )
            ]
        )
        if update_failures:
            raise SystemExit(1)
        return

    if not args.source or not args.repo_prefix:
        raise SystemExit("--source and --repo-prefix are required.")
    token = codecov_token()

    login = gh_value("api", "user", "--jq", ".login")
    owner = args.owner or login
    timestamp = int(time.time())
    commit = source_head(args.source)

    heading(
        "Repo A: a fresh copy at HEAD "
        "(zensical_target: GitHub Pages, code_coverage: on)"
    )
    repo_a_name = f"{args.repo_prefix}-integration-test-{timestamp}-a"
    dest_a = local_clone_dir(repo_a_name)
    repo_a = f"{owner}/{repo_a_name}"
    step(f"Creating {repo_a} at HEAD ({commit[:7]})")
    create(
        args.source,
        commit,
        repo_a_name,
        dest_a,
        owner,
        login,
        "GitHub Pages",
        code_coverage=True,
        leaf=args.leaf,
    )
    failures_a: list[str] = []
    step("Setting test secrets")
    provision_test_secrets(repo_a)
    provide_codecov_token(repo_a, token)
    verify(repo_a, dest_a, failures_a, zensical_ghpages=True)
    step("Merging Repo A's setup PR")
    # Before the checks that depend on it: the Renovate edits, and a lychee exclusion
    # for this template's docs, whose new pages publish only when it releases.
    setup_run = open_pr_wait_and_merge(
        repo_a,
        dest_a,
        "integration-test/setup",
        "chore: set up Repo A for the integration test",
        edit=prepare_repo_a(args.source),
    )
    check_coverage_upload(repo_a, setup_run, failures_a)
    check_setup_links_and_images(repo_a, dest_a, args.source, failures_a)
    check_copier_update_check(repo_a, failures_a, expect_update_available=False)
    check_noop_update(dest_a, commit, failures_a)
    check_bad_title_blocks_merge(repo_a, dest_a, failures_a)
    check_failing_tests_block_merge(repo_a, dest_a, failures_a)
    check_release_flow(repo_a, dest_a, failures_a)
    check_docs_publish(repo_a, dest_a, failures_a)
    # Run last: a GitHub Pages repo's homepage link in README.md returns 404 until the
    # first Pages deployment propagates, which it has by this point.
    check_repo_health_check(repo_a, failures_a)
    check_abandoned_dependencies(repo_a, failures_a)
    check_broken_link_fails(repo_a, dest_a, failures_a)
    check_prerelease_flow(repo_a, dest_a, failures_a)
    check_renovate_app(repo_a, failures_a)
    check_all_contributors(repo_a, dest_a, login, failures_a)

    old_ref = latest_stable_tag(args.source)
    heading(
        f"Repo B: a copy at {old_ref}, for you to update by hand (zensical_target: "
        "docs-site Directory in Repo, code_coverage: off)"
    )
    repo_b_name = f"{args.repo_prefix}-integration-test-{timestamp}-b"
    dest_b = local_clone_dir(repo_b_name)
    repo_b = f"{owner}/{repo_b_name}"
    step(f"Creating {repo_b} at {old_ref}")
    create(
        args.source,
        old_ref,
        repo_b_name,
        dest_b,
        owner,
        login,
        "docs-site Directory in Repo",
        code_coverage=False,
        leaf=args.leaf,
    )
    step("Setting test secrets")
    provision_test_secrets(repo_b)
    failures_b: list[str] = []
    verify(repo_b, dest_b, failures_b, zensical_ghpages=False)
    if setup_b := prepare_repo_b(args.source):
        step("Merging Repo B's setup PR")
        open_pr_wait_and_merge(
            repo_b,
            dest_b,
            "integration-test/setup",
            "chore: set up Repo B for the integration test",
            edit=setup_b,
        )
    # Repo B is at the newest release, so main has no update; a branch recording
    # the commit before that release does.
    legacy_b = not Path(dest_b, ".github", "workflows", MONTHLY_MAINTENANCE).exists()
    check_copier_update_check(
        repo_b, failures_b, expect_update_available=False, legacy=legacy_b
    )
    step("Pushing a branch that records an older template version")
    older = push_older_recorded_version(dest_b, args.source, old_ref)
    check_copier_update_check(
        repo_b, failures_b, expect_update_available=True, ref=older, legacy=legacy_b
    )
    # The runbook as of main, which this run tests; latest is the last release's.
    runbook = docs_page_url(
        "maintaining/integration-testing/runbook-github.md", version="dev"
    )
    summary(
        [
            RepoResult(
                "Repo A", repo_a, dest_a, failures_a, url=f"https://github.com/{repo_a}"
            ),
            RepoResult(
                f"Repo B (at {old_ref}, before updating)",
                repo_b,
                dest_b,
                failures_b,
                url=f"https://github.com/{repo_b}",
            ),
        ],
        runbook,
    )

    if failures_a or failures_b:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("\nStopped. Run cleanup to delete what this run created.")
