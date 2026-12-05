# Wikipedia Intelligence

Compare how much Wikipedia articles are **read** and **edited** over any period, and get an
LLM-written explanation of what stands out. The explanation includes a root-cause
hypothesis, a confidence score, and an evidence chain whose every number is checked
against the source data.

The service is built on the [Wikimedia REST API](https://wikimedia.org/api/rest_v1/), which
is public and needs no token. It has three parts: a FastAPI service, a Redis cache and a
Streamlit dashboard.

## Quickstart (60 seconds)

**Prerequisites:** Docker with Compose. An OpenAI API key is optional; without one,
everything except `/analyze` works.

```sh
cp .env.example .env
# In .env:
#   WIKIPEDIA_USER_AGENT  identify yourself; Wikimedia requires it,
#                         e.g. "WikiIntelligence/0.1 (you@example.com)"
#   OPENAI_API_KEY        set it to enable the AI analysis
docker compose up --build -d
```

| What | Where |
|---|---|
| Dashboard | http://localhost:8501 |
| API docs (Swagger) | http://localhost:8000/docs |

The dashboard opens on *Albert Einstein* and *Oppenheimer (film)*, May to October 2023.
Both spike in July, when the film was released. Click **Analyze** for the AI analysis.
`docker compose down` stops everything.

## What it does

### The metrics, and why these
| Signal | Meaning |
|---|---|
| **Page views** | Reader attention: how often the article was read, by platform and reader type (humans, crawlers, automated). Available from July 2015. |
| **Edits** | Editor activity: how often the article was changed, by editor type (registered, anonymous, bots). |
| **Correlation** (in `/analyze`) | Pearson correlation of each signal between every pair of articles, over every day or month in the range: do the two topics rise and fall together? |

Together they separate "people are reading about this" from "something about this
changed". A film release mostly draws readers; a death or breaking news also brings a
rush of edits. Comparing articles exposes shared causes, such as a film sending readers to
the people in it. The LLM interprets these numbers but never computes them: the backend
computes the correlations, and checks every number the model cites against the data.

### Endpoints

| Endpoint | Returns |
|---|---|
| `GET /page_views` | Views of one article per day or month, filtered by platform (`access`) and reader type (`agent`). `start` and `end` are both included. |
| `GET /page_edits` | Edits to one article per day or month, filtered by editor type (`agent`). `end` is excluded, as in Wikimedia's own API. |
| `POST /analyze` | For 1 to 5 articles over one range (both dates included): a short narrative, a root-cause hypothesis (or `null` when the data doesn't support one), a confidence from 0 to 1, the correlations, and evidence items, each marked `verified` when its number matches the Wikimedia data. |
| `GET /health` | Liveness check; it doesn't depend on Wikimedia, Redis or OpenAI. |

```sh
# Daily human page views for July 2023
curl "http://localhost:8000/page_views?article=Albert_Einstein&granularity=daily&start=2023-07-01&end=2023-07-31&agent=user"

# Monthly edits for May to October 2023 (end excluded, so it's 1 November)
curl "http://localhost:8000/page_edits?article=Albert_Einstein&granularity=monthly&start=2023-05-01&end=2023-11-01"

# AI analysis comparing two articles (needs OPENAI_API_KEY)
curl -X POST http://localhost:8000/analyze -H "Content-Type: application/json" \
  -d '{"articles": ["Albert Einstein", "Oppenheimer (film)"], "granularity": "monthly",
       "start": "2023-05-01", "end": "2023-10-31", "agent": "user"}'
```

**Errors** use FastAPI's `{"detail": "..."}` body. The status says whether to retry:

| Status | Meaning |
|---|---|
| 400, 404, 422 | Change the input. 404 means no data, naming the article; 400 carries Wikimedia's reason. |
| 502, 503, 504 | Safe to retry. 503 includes `Retry-After` when Wikimedia sends one. |

The full contract is in [guidelines/design.md](guidelines/design.md#errors).

### Things to try in the dashboard
| Try | You'll see |
|---|---|
| *Barbie (film)*, *Oppenheimer (film)*, *Margot Robbie*, daily, 2023-06-15 to 2023-08-31 | All three peak on the release weekend; Barbie and Margot Robbie's views correlate at 0.96. |
| *Elizabeth II* and *Charles III*, daily, 2022-08-15 to 2022-10-15 | The only pair where **edits** correlate too (0.92): breaking news brings editors as well as readers. |
| *Chernobyl (miniseries)* and *Chernobyl disaster*, daily, 2019-05-01 to 2019-07-15 | The history article peaks a week *before* the series article. |
| Add a misspelled title, such as *Albrt Einsteinn* | A warning for that article only; the rest load, and Analyze leaves it out. |
| *Basalt*, daily, 2023-07-01 to 2023-07-07 | Readers but no edits: shown as zero edits, with a note. |

## How it works

`src/backend/` is the FastAPI service. Thin routers validate input with pydantic models and
`Literal` types that mirror Wikimedia's path segments, then call a client. The
`WikimediaClient` normalizes each title and percent-encodes it as a single path segment,
which guards against path injection and SSRF. It checks Redis before calling Wikimedia, so
every endpoint shares one cache, kept for a day. `/analyze` fetches each article's views
and edits concurrently and computes the correlations. It sends the series to the OpenAI
Responses API with structured output, then checks every evidence number against the
fetched data. All upstream failures go through one mapping in `api/errors.py` to logged,
retry-aware HTTP errors. Shared clients are created once at startup and injected as
dependencies, which is also how the tests replace them.

`src/frontend/` is a Streamlit dashboard that only talks to the API over HTTP. The
backend stays light: it fetches and validates data, and passes Wikimedia's numbers through
unchanged. The dashboard does the presentation and input normalization: snapping monthly
ranges to whole months, sending the edits endpoint the day after the chosen end date,
filling days with no activity with zeros, and deciding what to retry. Some of the main
decisions:
- `/analyze` takes one range with both dates included and aligns the two Wikimedia calls
  itself, because its result is only correct if both series cover the same days.
- "No data" is a 404, not an empty list, so a misspelled title can't pass for a quiet
  article.
- The LLM runs only when the user clicks Analyze, and its results are cached.

Every decision and its reason is in
[guidelines/design.md](guidelines/design.md). The trade-offs I accepted and future
improvements are in [guidelines/notes.md](guidelines/notes.md).

```
src/backend/
  main.py              app, lifespan (shared clients), validation logging
  api/routes/          health, metrics (/page_views, /page_edits), llm (/analyze)
  api/errors.py        error classes; upstream failures -> logged HTTP errors
  api/dependencies.py  client injection
  clients/             Wikimedia, OpenAI and the Redis response cache
  models/              pydantic request, response and filter models
src/frontend/          Streamlit dashboard (HTTP only; never imports the backend)
tests/                 unittest suites for the backend and the frontend
guidelines/            design.md (decisions), notes.md (trade-offs, future work)
backend.Dockerfile, frontend.Dockerfile, compose.yml (api, frontend, redis)
```

### Production concerns

| Concern | How it's handled |
|---|---|
| **Correctness** | Numbers pass through unchanged from Wikimedia, verified against the live API, including Wikimedia's quirks: page views include `end` but edits exclude it, monthly edits drop a partial month, and days with no activity are left out. Monthly totals match daily totals, and LLM evidence is checked number by number. |
| **Security** | Titles are encoded as one path segment, and `.` and `..` are rejected. Every enum filter is an allowlist. Article titles reach the LLM as JSON data, never instructions. The OpenAI key is a `SecretStr`, read at runtime and kept out of images (`.dockerignore`) and logs. Containers run as non-root, and Redis is published on `127.0.0.1` only. |
| **Performance** | One shared async HTTP client, a Redis cache of Wikimedia responses (a day), concurrent fetching in `/analyze`, and a one-hour dashboard cache so reruns and repeat analyses are free. Nothing blocks the event loop. |
| **Operability** | `docker compose up` with health checks, and the API waits for Redis to be healthy. Every error is logged once (WARNING for input, ERROR for upstream), titles are logged with `%r` so they can't inject log lines, and the API keeps working if Redis goes down. |

**Persistence:** fetched data is cached in Redis rather than stored in a database.
Wikimedia's numbers for past days don't change, so a cache keyed by request URL gives most
of the benefit. To add a database, a store keyed by article, metric, filters and date
would sit behind the same `ResponseCache` boundary in `WikimediaClient`. The routes and
the dashboard wouldn't change.

## Configuration

All settings are environment variables; see [.env.example](.env.example).

| Variable | Required | Purpose |
|---|---|---|
| `WIKIMEDIA_API_URL` | Yes | Wikimedia REST API base URL. |
| `WIKIPEDIA_USER_AGENT` | Yes | Identifies this client; Wikimedia requires a descriptive User-Agent. |
| `OPENAI_API_KEY` | For `/analyze` | Without it, `/analyze` returns 503 and everything else works. Never logged. |
| `LLM_MODEL` | No | OpenAI model (default `gpt-6-luna`). |
| `LLM_REASONING_EFFORT` | No | `low`, `medium` (default) or `high`. |
| `REDIS_URL` | No | Redis for the Wikimedia cache; empty runs without one. Compose sets it for you. |
| `CACHE_TTL_SECONDS` | No | How long cached responses are kept (default 86400, one day). |
| `LOG_LEVEL` | No | Default `INFO`. |