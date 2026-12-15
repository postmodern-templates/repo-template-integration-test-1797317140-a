# Render Tests

The render tests check this template without contacting GitHub or Azure DevOps: each renders the
template into a temporary directory with a set of answers and checks the output. PR Validation
runs them on every PR, and `mise run test` runs them locally. What needs a real repo, such as
whether a workflow runs, is left to [integration testing](integration-testing/index.md).

Most tests run once per entry in `tests/answer_matrix.py`'s `ANSWER_MATRIX`, a set of answer
combinations chosen to use every value of every question at least once. `INVALID_ANSWER_MATRIX`
lists combinations the questions' validators must reject.

## `tests/test_render.py`

| Test | Checks |
| --- | --- |
| `test_render_combination` | Each `ANSWER_MATRIX` entry renders, and the output passes every structural check (below) |
| `test_update_from_last_tag` | A copy at this repo's last release tag updates to the current template, and the result passes the same checks |
| `test_update_from_prerelease` | A copy at a prerelease updates with no `--vcs-ref`, as the `copier-update` task does |
| `test_author_prestaged_as_contributor` | A public project's first copy credits its author in `.all-contributorsrc` and README.md |
| `test_leaf_fold_keeps_output` | A leaf template's folded `template/` renders the same Standard project as this template |
| `test_nested_template` | A Template child copies with its tasks, and a project copies from that child |

The structural checks, in `_check_all()`:

| Check | Function |
| --- | --- |
| Every TOML, JSON, and YAML file parses | `_check_structured_files()` |
| Workflows pass jactionlint | `_check_jactionlint()` |
| TOML passes tombi | `_check_tombi()` |
| Markdown passes rumdl | `_check_rumdl()` |
| `.github/settings.yml` passes gh-settings' validation | `_check_gh_settings()` |
| The docs build with Zensical | `_check_zensical_build()` |
| Links resolve, checked by lychee | `_check_lychee()` |

## `tests/test_content.py`

Checks the rendered content and config agree with each other, per `ANSWER_MATRIX` entry.

| Test | Checks |
| --- | --- |
| `test_nav_completeness` | `zensical.toml`'s nav and the `docs/` tree list the same pages |
| `test_hook_tools_available` | Every prek hook's tool is installed by mise |
| `test_prek_pins_renovate_can_update` | Every prek hook is local or builtin, so `mise.toml` pins its tool where Renovate can update it |
| `test_python_lint_clean` | Every Python file passes the render's own `ruff check` and `ruff format` |
| `test_azdo_pipelines_registered` | Every Azure Pipelines file has a matching `_tasks` entry that registers it |
| `test_azdo_api_urls_use_project_id` | Azure Pipelines REST calls name the project by ID, not by name |
| `test_renovate_parent_dependencies_listed` | Renovate's parent-dependencies rule lists every dependency the template pins |
| `test_no_release_tooling_without_releases` | A project that doesn't publish releases gets no release tooling |
| `test_key_vault_wiring` | Each job that reads a secret fetches it from Key Vault, or none does |

## `tests/test_validators.py`

| Test | Checks |
| --- | --- |
| `test_invalid_combination_rejected` | Each `INVALID_ANSWER_MATRIX` entry is rejected with its expected error |

## `tests/test_answer_matrix_coverage.py`

| Test | Checks |
| --- | --- |
| `test_answer_matrix_covers_all_choices` | Every choice of every question appears in some `ANSWER_MATRIX` entry |
| `test_warn_on_unanswered_required_questions` | Warns about a question with no default that no entry answers |
