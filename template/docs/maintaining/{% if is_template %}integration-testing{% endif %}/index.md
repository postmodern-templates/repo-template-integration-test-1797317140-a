# Integration Testing

Integration testing is the last check before every release. It creates real repos from the
current template on GitHub and Azure DevOps and exercises them: it registers pipelines, runs
workflows, opens PRs, and cuts a release. That catches what the [render tests](../render-tests.md)
can't, since they never leave this machine. The template ships for both platforms, so every
release is tested on both.

## Runbooks

Each runbook lists what you do, from setup to cleanup:

- [GitHub](runbook-github.md) and [Azure DevOps](runbook-azdo.md): before every release.
- [Azure Key Vault](runbook-key-vault.md): when the Key Vault wiring changes. A Key Vault run
  needs an Azure account, so it isn't part of the per-release run, and its runbook keeps a
  record of each run.

## Your Part

A run creates two repos per platform. The script checks Repo A, a copy at `HEAD`, on its own;
[Automated Checks](automated-checks.md) lists every check and the function that runs it. Your
part is what a script can't do:

- Judge whether each item in Repo A's setup checklist applies to the platform.
- Update Repo B, a copy at the last release, by hand, the way a user would, prompts included,
  then run the task that verifies the update.
- On GitHub, confirm that Repo A's installed GitHub Apps include Renovate.

## When a Check Fails

The terminal shows each step and each check's `[PASS]` or `[FAIL]`, and a summary at the end.
The run's log directory, `.cache/integration-test/<timestamp>-<platform>/` in this template's
clone, holds everything else: `run.log` with every command and its output, and the log of
every workflow or pipeline run the script waited on. Fix the cause, run the platform's cleanup
task, and start again. The cleanup finds test repos by name, so it also removes what a run that
stopped partway left behind.
