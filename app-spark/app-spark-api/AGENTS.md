## Context

You are in the ap-spark repo, helping implement features, fix bugs, and refactor existing code.

## Common workflows

* Starting work in a fresh git worktree: copy the gitignored `settings_local.yaml` and
  `charts/app-spark-api/charts/*.tgz` from the main checkout (Helm tests fail without the latter),
  `uv sync` here and in `../agent`, then run the full test suite. Only live e2b/bkaidev tests may skip.
* Making a bkaidev gateway model honour thinking settings (adding to or changing
  `_GATEWAY_THINKING_PROFILES` in `app_spark_api/infras/llm/models.py`): follow docs/misc.md's
  「为网关模型适配 thinking」. Probe the model with `scripts/probe_gateway_thinking.py` before writing an
  entry, and never list a `reasoning_effort` value the probe did not see the gateway accept: an
  unaccepted value fails the request with HTTP 400.
* Django migrations: always generate or regenerate migrations with `uv run python manage.py makemigrations`
  instead of hand-editing, manually renaming, or re-pointing `dependencies`—including when resolving
  migration number/dependency conflicts after a rebase. Do not manually format generated migration files.

## Coding style

* For Python files, follow PEP-8.
* After editing Python files, run:
    - formatting: `uv run ruff format {filename}`
    - type-checking: `uv run mypy {filename}`
* Add Sphinx-style doc to public Python APIs. Include a short usage example for APIs whose invocation is not obvious.

### Design conventions

* Prefer frozen attrs classes for internal configuration and data models, and use cattrs to structure and validate untyped input.
    - Translate library validation failures into domain-level exceptions at module boundaries.
* Avoid Django `choices=<values>` when defining models if the values might change in the future, document the supported values instead.
* Put pure queries on the model's manager/queryset, not in services; services orchestrate (transactions, translating database errors into domain exceptions).
* Failures leave the API as `{"code", "detail"}`, plus `data` for `VALIDATION_ERROR` only. Raise an
  `error_codes.*` entry at the boundary, or map a domain exception in `api.py`; do not raise
  `HttpError` or hand-build a `{"detail": ...}` body. Routes declare `**ERROR_RESPONSES` so OpenAPI
  matches. See 「调用接口」 in docs/dev_guide.md.
* `conf.yaml.tpl` is the reference for every setting. Adding, renaming, removing or changing the default of a
  setting in `app_spark_api/settings/` means updating its template entry in the same change, marked 必填, 可选
  (with the default) or 按条件必填; `tests/settings/test_conf_template.py` fails when the keys drift. Docs
  name settings as 必填/可选 and link to the template instead of repeating values or field lists.

### Running tests

* Run all tests: `uv run pytest --reuse-db -s --maxfail=1 tests/`
* ALWAYS prefer specifying test files for efficiency
* Run test commands outside the command sandbox: it blocks localhost TCP, so `Connection refused` from a local service means the sandbox, not a stopped server.
* `tests/api/test_conversations.py` spawns real agent processes instead of mocking them, so it
  needs the agent's virtualenv: run `cd ../agent && uv sync` first. Without it the tests skip
  with a reason rather than failing.
    - It also uses `live_server`, because a spawned Runtime replicates its state over a real
      socket and cannot reach an in-process test client.
    - Replication lands *after* the run's event stream has been sent, so read-backs poll
      (`wait_for_replication`) rather than assuming the database is already up to date.
* Live Forgejo tests live in `tests/api/live_forgejo/` and are not collected unless
  `APP_SPARK_FORGEJO_LIVE=1`. That job starts the sibling `repo-server/forgejo` test
  instance (`just test-up`) the way conversation tests spawn the Agent. Missing Forgejo
  fails the job, it does not skip. `just` and Docker must be on PATH.
* Changes touching `../app-spark-ui` or UI-facing API/SSE behavior should proactively run
  real-browser acceptance via `agent-browser`: follow docs/dev_guide.md's 「真实浏览器验收」
  (always use an isolated session, temp ports, and SQLite before `django.setup()`, and clean up
  processes/temp files afterwards).