# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A take-home assignment (brief in [guidelines/AI_ML — Home Assignment.pdf](guidelines/AI_ML%20—%20Home%20Assignment.pdf)): a small production-grade HTTP service that pulls data from an external API and serves (1) an endpoint returning an insight over a given period and (2) an LLM endpoint that writes a short narrative over those numbers, with a root-cause hypothesis, a confidence score and an evidence chain that points back to the underlying numbers.

The chosen integration is the **Wikimedia REST API** (Wikipedia page views and edits per article), branded "Wikipedia Intelligence". Reviewers read the code like a PR and grade on correctness (numbers must match the source), code quality (no dead code), security (no tokens in the repo or logs, no injection or SSRF through user input), performance (caching or persisting upstream data, no blocking of the event loop), and operability (README quickstart, `docker compose up`). The submission also needs a NOTES.md, or a README section, covering run steps, an architecture tour, next steps and AI usage.

## Environment and commands

- Python **3.15** (`.python-version`), managed with **uv**; the build backend is `uv_build`. `src/` holds two siblings, `backend/` and `frontend/`. `pyproject.toml` sets `[tool.uv.build-backend] module-name = "backend"`, because uv_build otherwise looks for a `tempo_takehome` package. Only `backend` is packaged; the frontend is a script run with `streamlit run`.
- The local virtualenv is at `./venv` (not `.venv`). It also holds sqlalchemy and alembic, which `pyproject.toml` does not declare yet. When code starts relying on one of them, add it with `uv add <pkg>`.
- Configuration comes from environment variables through pydantic-settings (`backend/config.py` `Settings`, cached by `get_settings()`). See `.env.example`: `WIKIMEDIA_API_URL`, `WIKIPEDIA_USER_AGENT` (Wikimedia requires a descriptive User-Agent), `OPENAI_API_KEY`, `LLM_MODEL`, `LLM_REASONING_EFFORT`, `REDIS_URL` (empty means no cache; use `127.0.0.1`, not `localhost`, on Windows) and `CACHE_TTL_SECONDS` (default one day). `Settings` doesn't set `env_file`, so `.env` is not loaded automatically.
- `.env` also holds `DATABASE_URL`, which `Settings` doesn't read yet. It is kept on purpose for a possible database; don't remove it or treat it as a typo. Add it to `Settings` and `.env.example` if that integration is built. Other Wikipedia APIs (such as resolving redirects) are out of scope; see `guidelines/notes.md`.

```sh
uv sync                                          # install dependencies
uv run uvicorn backend.main:app --app-dir src --env-file .env  # run the API (docs at /docs)
docker compose up --build -d                     # or run both in Docker: API on 8000, dashboard on 8501
uv sync --group frontend                         # dashboard dependencies (streamlit, pandas)
uv run streamlit run src/frontend/streamlit_app.py  # dashboard on :8501; set API_URL if the API isn't on localhost:8000
```

On this Windows machine, `--reload` hangs: uvicorn detects the change, but the old worker keeps serving stale code. Run without it and restart the server after code changes.

Unit tests use the standard library's `unittest` and live in `tests/backend/` and `tests/frontend/`. Neither touches the network, Redis or OpenAI:
- **Backend:** fakes in `tests/backend/fakes.py` (`FakeWikimedia` on `httpx.MockTransport`, `FakeRedis`, `FakeLLM`), wired in through `app.dependency_overrides`. Route tests subclass `RouteTestCase` from `tests/backend/route_test_case.py`, and each router has its own `test_<router>_route(s).py`.
- **Frontend:** runs the real script with Streamlit's `AppTest` and patches `httpx.Client.request` with a `FakeApi`.

Every edge case in `guidelines/design.md` has a test; add one with each new rule.

```sh
uv sync --group frontend                          # the frontend tests need streamlit and pandas
uv run python -m unittest discover -s tests -t .  # all tests; -s tests/backend for one side
uvx ty check --python venv src tests              # type check
```

The test packages set the backend's environment before it is imported (see `tests/backend/__init__.py`), so a developer's `.env` or `OPENAI_API_KEY` can't leak into a test run.

Docker: there are two images, and both Dockerfiles are at the repo root.

- `backend.Dockerfile` installs the locked dependencies with uv (`uv sync --locked --no-dev`), copies only `src/backend`, and runs uvicorn as a non-root user.
- `frontend.Dockerfile` installs only the `frontend` dependency group (`--only-group frontend`), copies only `streamlit_app.py`, and runs Streamlit on port 8501 as a non-root user.

`compose.yml` has three services:

- `api` reads `.env` at runtime through `env_file` and has a healthcheck on `/health`.
- `frontend` reaches the API at `http://api:8000` through `API_URL`, waits for `api` to be healthy, and has a healthcheck on `/_stcore/health`.
- `redis` caches Wikimedia responses. It keeps nothing on disk and is published on `127.0.0.1:6379` only, for running the API outside Docker. `api` waits for it to be healthy and gets `REDIS_URL=redis://redis:6379/0` from compose.

`.dockerignore` keeps `.env` and the local virtualenvs out of both images. Stop any local servers on ports 8000 and 8501 before running `docker compose up`.

## Architecture

`src/` has two parts side by side: `backend/` (the FastAPI service, importable as `backend`) and `frontend/` (the Streamlit dashboard).

The FastAPI app is in `backend/main.py`, which builds the app from `Settings` and mounts the routers. The backend has three layers, all under `backend/`:

- `api/routes/`: thin routers (`health`, `metrics`, `llm`). Routes validate input with `Annotated[..., Query(...)]` and the `Literal` aliases in `models/filters.py` (`Access`, `ReaderAgent`, `EditorType`), which mirror the Wikimedia path segments, then delegate to a client. `api/errors.py` holds the backend's error classes (`InvalidArticleTitleError`, `EmptyEditsRangeError`, `LLMRefusalError`, raised by the clients) and the mappings from upstream failures to logged HTTP errors: `wikimedia_errors` (used by every route) and `llm_errors` (used by `/analyze`).
- `clients/`: wrappers around outside services. `WikimediaClient` takes an injected `httpx.AsyncClient`, normalizes and URL-encodes the article title (`quote(..., safe="")` is the guard against path injection and SSRF), builds the Wikimedia per-article URL, and parses the response into pydantic models. `OpenAIClient` wraps the OpenAI SDK with the configured model.
- `models/`: pydantic schemas. `metrics.py` mirrors the Wikimedia response shapes. `filters.py` defines `FilterParams` (granularity, start, end) and serializers that turn datetimes into Wikimedia's `YYYYMMDD` and `YYYYMMDDHH` path formats.

Shared clients (`httpx.AsyncClient` with the Wikimedia User-Agent, `AsyncOpenAI`, and the Redis-backed `ResponseCache` from `clients/cache.py`, which `WikimediaClient` checks before every Wikimedia call) are created in the `lifespan` in `backend/main.py`, stored on `app.state`, and injected into routes through `backend/api/dependencies.py` (`WikimediaClientDep`, `OpenAIClientDep`). `POST /analyze` (`api/routes/llm.py`) takes up to five articles, fetches each one's page views and edits concurrently, computes the Pearson correlation for every pair of articles, sends them as JSON to `OpenAIClient.analyze` (OpenAI Responses API with structured output into `LLMAnalysis`), and marks each evidence item `verified` by checking it against the fetched data. Its models are in `models/analysis.py`. Never call the real OpenAI API without asking; test with a stub client through `app.dependency_overrides`.

`src/frontend/streamlit_app.py` is a single-page Streamlit dashboard that calls the API over HTTP and never imports backend code. It handles input normalization: snapping monthly ranges, sending `/page_edits` the day after the end date, and filling in zero periods. See the Frontend section of `guidelines/design.md`.

## Design conventions

Explicit design decisions and the reasons for them are recorded in [guidelines/design.md](guidelines/design.md). Read it before changing behavior, and add every new design decision to it as it's made. Future improvements and trade-offs we chose not to act on go in [guidelines/notes.md](guidelines/notes.md).

- Keep the backend API light. It fetches and validates the data, does only minimal shaping with pydantic, and hands the data to the frontend, which handles formatting, table layout and input normalization such as date snapping.
- Model all data with pydantic (`BaseModel`); don't use dataclasses.
- Build features in small, reviewable steps. Don't add new modules or layers until they're needed.

## Wikimedia API quirks (verified against the live API)

- Pageviews `end` is inclusive and edits `end` is exclusive.
- With monthly granularity, pageviews counts a partial last month and the edits API drops it.
- Both APIs omit periods with zero counts and return **404** when every period in the range is zero, so a 404 doesn't always mean the article is missing.
- Timestamp formats differ: pageviews uses `2024010100`, edits uses `2024-01-01T00:00:00.000Z`.
- Edits data starts in 2001; pageviews data starts on 2015-07-01. Both include recent days. Bursts of requests get a 429.
