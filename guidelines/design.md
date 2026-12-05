# Design decisions

The explicit design decisions for this service, each with the reason behind it.

## Architecture

### A light backend; the frontend does formatting
The API fetches data from Wikimedia, validates it, does only minimal shaping with pydantic, and returns it. The frontend handles formatting, tables and charts, and input normalization. That includes snapping dates to whole months for monthly queries.

*Why:* it keeps the API small, true to form, easy to review, and keeps presentation in one place.

### Pydantic for all data models
Every request, response and internal data structure is a pydantic `BaseModel`. The code doesn't use dataclasses.

*Why:* one modeling approach across the codebase, with validation and serialization built in.

### Shared clients are created once, at startup
The FastAPI `lifespan` creates one `httpx.AsyncClient` for Wikimedia (with the required User-Agent and a 10-second timeout), one `AsyncOpenAI` client when a key is set, and one Redis client when `REDIS_URL` is set. They are stored on `app.state`, closed on shutdown, and handed to routes through dependencies (`WikimediaClientDep`, `OpenAIClientDep`).

*Why:* connections are reused across requests instead of being opened per call, the User-Agent and timeouts are set in one place, and tests can replace any client through FastAPI's dependency overrides without patching.

## Wikimedia data

### Page views and edits are the metrics
The service reports two signals per article and period: **page views** (how often it was read) and **edits** (how often it was changed). `/analyze` adds the **correlation** of each signal between every pair of articles.

*Why:* together they separate reader attention from editor activity. A film release mostly draws readers; a death or other breaking news also brings a rush of edits. Comparing articles exposes shared causes, as when the *Oppenheimer* film pulled readers to *Albert Einstein*. Both signals come from one public API that needs no credentials, with page views back to July 2015.

### Dates pass through unchanged; the frontend aligns the end date
The backend sends `start` and `end` to Wikimedia exactly as given, so each endpoint keeps Wikimedia's own rules for the end date. On `/page_views` the `end` date is included. On `/page_edits` it is not: to include a day or month, `end` must be the day after it. Each route's docs say which rule it follows.

**Frontend requirement:** when the user picks an end date, the frontend sends that date to `/page_views` and the following day to `/page_edits`, so both cover the same range. A single-day query to `/page_edits` therefore always has `end` one day after `start`.

*Why:* this follows from the light-backend decision, because aligning date ranges is input normalization. It was first done in the backend, which contradicted that decision.

### `/page_edits` rejects `start == end`
Because the `end` date isn't included, `start == end` is an empty range. Wikimedia doesn't return nothing for it. It returns data from `start` to the end of that month. The client's `get_page_edits` raises `EmptyEditsRangeError` for this input, and the route turns it into a logged 422, the same way it handles an invalid article title. `/page_views` is unaffected, because there `start == end` is a valid single day. The shared `FilterParams` model stays the same for both routes.

*Why:* the backend validates input but doesn't adjust it. The rule belongs to Wikimedia's edits API, so it lives in that client call and not in a separate filter model.

### Partial months are the frontend's concern
With monthly granularity, a range that ends mid-month is counted differently by the two APIs: pageviews includes the partial month and edits drops it. The backend passes the range to Wikimedia unchanged.

*Why:* this follows from the light-backend decision. The frontend's date inputs should offer whole months. This isn't a problem with Wikimedia but our apps purpose.

## Caching

### Wikimedia responses are cached in Redis for a day
`WikimediaClient` checks Redis before calling Wikimedia, using the full request URL as the key. It stores 200 responses and 404s (no data in the range) for `CACHE_TTL_SECONDS`, which defaults to one day. Errors that may clear up on their own (400, 429, 5xx) are never cached. Redis keeps nothing on disk and evicts the least recently used entries when it reaches 256 MB.

*Why:* Wikimedia's numbers for past days don't change, and it rate limits bursts. The cache sits in the client, so `/page_views`, `/page_edits` and `/analyze` share it. The dashboard always loads an article's views and edits before the user can click Analyze, and the frontend and `/analyze` build the same URLs (including the edits end-date shift). So the analysis reads the cached responses and goes to Wikimedia only for data the dashboard hasn't loaded. One day keeps recent days reasonably fresh, since Wikimedia publishes each day's data within about a day.

### The cache is best effort
If Redis is slow or down, the failure is logged at WARNING and the request goes to Wikimedia. Redis timeouts are one second. Without `REDIS_URL`, the API runs with no cache and logs that once at startup.

*Why:* a cache outage should slow the service down, not break it.

### Two cache layers, with different jobs
The dashboard caches API responses with Streamlit's `st.cache_data` for one hour (up to 500 metrics responses and 50 analyses), shared by everyone using that Streamlit server. The API caches Wikimedia responses in Redis for a day, shared by every client of the API. Neither caches failures.

*Why:* the dashboard's cache makes reruns (changing the charted signal, or any widget) free without even calling the API, and keeps a repeated Analyze click from reaching the LLM. The Redis cache serves every caller, including `/analyze` and curl, and spares Wikimedia.

## Errors

### Status codes tell the frontend whether to retry
Every error body is FastAPI's standard `{"detail": "..."}`.

| Situation | Status | Retry? |
|---|---|---|
| Invalid input: a bad title, an end date before the start, or `start == end` on `/page_edits` | 422 | No |
| Wikimedia rejected the query (for example, a monthly range without a full month) | 400, including Wikimedia's reason | No, change the input |
| No data for the article and range | 404 | No |
| Wikimedia rate limiting | 503, with `Retry-After` when Wikimedia sends it | Yes, after the wait |
| Wikimedia timed out | 504 | Yes |
| Wikimedia returned a server error, was unreachable, or sent a malformed response | 502 | Yes |

*Why:* the frontend can decide whether to retry from the status code alone. The possible errors are listed in the OpenAPI docs for each route.

### A Wikimedia 429 becomes our 503
*Why:* a 429 would tell our caller that it is sending too many requests. The real problem is that our service is being rate limited by Wikimedia, which makes our service temporarily unavailable, and 503 says that.

### Every error is logged
Problems caused by user input are logged at WARNING. Failures on Wikimedia's side are logged at ERROR, so alerts can watch ERROR alone. Article titles are logged with `%r`, so a title containing a newline can't fake extra log lines. Logs never contain headers or secrets.

*Why:* every failure should be visible in the logs.

## LLM analysis

### `/analyze` takes one inclusive range and aligns the edits call itself
`POST /analyze` takes up to five articles and one range, and both `start` and `end` are inclusive. For each article, the route fetches page views over that range. It asks the edits API for the day after `end`, because that API leaves out its `end` date.

*Why:* unlike `/page_views` and `/page_edits`, this endpoint doesn't pass a caller's dates through to one Wikimedia API. It defines one range over two sources, and the analysis is only correct if both series cover the same days. Aligning the two calls is part of producing the analysis, not reshaping the caller's input, so it belongs in the backend.

### An edits 404 means zero edits in `/analyze`
If an article's page views load and its edits return 404, the analysis runs with an empty edits series for that article. A page views 404 for any article fails the whole request with a 404 that names the article. It doesn't skip that article and analyze the rest, because a comparison that silently drops an article would mislead. The dashboard already knows which articles loaded, so it sends only those.

*Why:* this is the same reasoning the dashboard uses. The page views show the title exists on Wikipedia, so the edits 404 usually means the range had no edits, which is itself a signal worth analyzing.

**Known limitation:** a redirect title (such as *Einstein* for *Albert Einstein*) has page views of its own but no edits, because edits are counted on the article it points to. It is analyzed as a quiet article with no edits.

### The LLM gets the raw series, and its evidence is checked
The model receives the page views and edits series as JSON, keyed by period. It returns structured output: a narrative, a hypothesis (null when the data doesn't support one), a confidence from 0 to 1, and evidence items that each name a metric, a period and a value. The backend looks up every evidence item in the fetched data and marks it `verified`. Mismatches are logged at WARNING. The model reasons before answering, with the effort set by `LLM_REASONING_EFFORT`.

*Why:* the brief asks for an evidence chain that points back to the numbers. Checking each item makes that chain trustworthy without trusting the model's arithmetic, and the model is asked only to cite numbers, never to compute them. Structured output removes free-text parsing.

### The evidence check is an exact lookup
An evidence item is `verified` only when its article, metric and period appear in the fetched data and its value matches exactly. A period that Wikimedia left out (a day with zero activity) isn't in the data, so citing it, even with the true value of zero, is marked unverified. The prompt tells the model to cite only periods that appear in the data.

*Why:* `verified` then always means "this exact row came back from Wikimedia", with no inference on our side. A cited absence is also weaker evidence than the numbers that moved.

### The backend computes correlations between articles
For every pair of articles, the backend computes the Pearson correlation of page views and of edits. It uses every period in the range and counts missing periods as zero. The correlations go to the model with the series and are returned in the response. A correlation is null when a series is constant (for example, no edits at all) or the range has only one period.

*Why:* whether two articles move together is the main question when comparing them, as with Albert Einstein and Oppenheimer (film). The model shouldn't do that arithmetic, so the backend computes the number and the model interprets it. The prompt also warns that correlation alone doesn't prove one article drives the other. This is the one place the backend does analysis rather than pass data through, because the number has to be exact to count as evidence.

### Daily analysis is limited to 732 article-days
In a daily request, the number of articles times the number of days can't be over 732, which is two articles over a year. Larger requests return 422. Up to five articles are allowed, and duplicates are rejected. Use monthly granularity for longer spans.

*Why:* every period of every article is sent to the model, so this keeps the prompt's size and cost bounded. Monthly granularity covers the full history in about 130 rows per article.

### LLM failures are retryable
A refusal or an unparseable answer returns 502, provider rate limiting returns 503, and a timeout returns 504. All of them are logged at ERROR, without the request or the API key. A missing `OPENAI_API_KEY` returns 503.

*Why:* these follow the same retry rules as the Wikimedia errors, so the frontend can handle both the same way.

## Frontend

### A Streamlit dashboard that only talks to the API over HTTP
`src/frontend/streamlit_app.py` is a single-page dashboard next to `src/backend/`. It calls the API at `API_URL` and never imports backend code. It isn't part of the packaged `backend` module, and its dependencies are in a separate `frontend` dependency group, so the API's Docker image doesn't install them.

*Why:* the two can be deployed and changed independently, and the dashboard uses only the public API contract that any other client would.

### One Docker image per service
`backend.Dockerfile` and `frontend.Dockerfile` sit at the repo root and share the same build context. Each image copies only its own code and installs only its own dependencies. `compose.yml` runs them as the `api` and `frontend` services, and the frontend reaches the API at `http://api:8000`.

*Why:* this keeps the separation above when the app is deployed. Neither image carries the other's code or packages.

### One series per article; every other filter is a single choice
Articles are a multiselect that also accepts any typed title, so several pages can be compared on one chart. Granularity, platform, reader type, editor type and the charted signal (page views or edits) are single-choice dropdowns. All filters are stored in the URL, so a view can be shared as a link.

*Why:* comparing pages, such as Albert Einstein and Oppenheimer (film), is the main use case. A single value for every other parameter keeps each series comparable.

### At most five articles, matching `/analyze`
The articles multiselect allows at most five, the same limit as the API's `/analyze`. A shared link with more keeps the first five.

*Why:* anything the dashboard shows can then be sent for analysis as it is, with no second limit for users to run into.

### The frontend owns input normalization
- **Monthly ranges:** with monthly granularity, the dashboard widens the range to whole calendar months. It leaves out the current month, which isn't over yet.
- **Edits end date:** it sends the chosen end date to `/page_views` and the following day to `/page_edits`.
- **Missing periods:** Wikimedia leaves out periods with no activity, and the dashboard fills them with zeros.

*Why:* this follows from the light-backend decision. As a result, the monthly totals match the daily totals over the same range.

### How the dashboard handles API errors
- **One failed article doesn't block the others:** they still load, and the failed one gets its own message.
- **Retryable errors** (502, 503, 504, or the API being unreachable) show an error with a Retry button, plus the `Retry-After` wait when the API sends one.
- **Other errors** show a warning with the API's explanation.
- **An `/page_edits` 404 for an article whose page views loaded** is shown as zero edits, with a note: "No edits recorded in this range. If this title is a redirect, use the article it points to." The views show the title exists, so the 404 means either a quiet range or a redirect, and the dashboard can't tell which (see [notes.md](notes.md#resolve-redirect-titles)).
- **Failed responses are never cached**, so a retry always asks the API again.

*Why:* this follows the retry rules in [Status codes tell the frontend whether to retry](#status-codes-tell-the-frontend-whether-to-retry). Inferring "no edits" only when views exist keeps the 404 decision intact: the backend still can't tell a quiet range from a misspelled title, but the frontend can rule out a misspelling using the other endpoint's answer. Only a redirect remains ambiguous, and the note tells the user.

### AI analysis runs only on request
The AI analysis section calls `/analyze` only when the user clicks Analyze. It sends the articles that loaded, with the same range and filters as the charts. Monthly ranges are already snapped to whole months, and the end date is sent as is, because `/analyze` treats it as inclusive. A response is cached for an hour for each distinct request, and kept in the session so other controls don't hide it. It disappears when the selection changes, so an analysis is never shown next to data it wasn't written about. Daily selections over 732 article-days disable the button and say why, matching the API's limit.

The section shows the narrative, the hypothesis (or that there is none), the confidence, the correlation for each pair of articles, and an evidence table that says for every number whether it matched Wikimedia. The evidence is a static table, so each observation wraps and shows in full. A warning appears when any cited number doesn't match.

*Why:* LLM calls cost money and take seconds, so they shouldn't run on every rerun. Sending only the articles that loaded means a bad title can't fail the analysis. Showing the check result for each number lets users see which claims rest on confirmed data.

### Growth is second half versus first half
Each article card shows totals for the range and a change figure. That figure compares the average per period in the second half of the range with the first half.

*Why:* comparing only the first and last period would make the number depend on one noisy day. A change figure based on averages is simple to explain, and each card's help text explains it.

## Testing

### Unit tests with `unittest`, with every outside service faked
The backend tests replace Wikimedia with `httpx.MockTransport`, Redis with an in-memory fake, and the LLM with a stub, all through FastAPI's dependency overrides. The frontend tests run the real dashboard script with Streamlit's `AppTest` and replace its HTTP client with a fake API. Each edge case recorded in this file has at least one test.

*Why:* the tests run in seconds with no network, no Redis and no API key, so they can run anywhere and never spend OpenAI credits. Faking at the HTTP boundary also covers the real request URLs and error mapping, not just the helper functions.

## Security

### Article titles are encoded as one path segment
Titles are percent-encoded with nothing marked safe, so characters like `/`, `?` and `#` are escaped. The titles `.` and `..` are rejected.

*Why:* the title goes into the Wikimedia URL path. Without these rules, a title could change which Wikimedia path is requested, which is a path-traversal or SSRF risk. Dots are not escaped, and the URL library resolves `.` and `..` as directory steps, so those two titles have to be rejected outright.

### Titles are at most 255 characters
Every endpoint rejects an empty title or one longer than 255 characters with a 422, before any request to Wikimedia.

*Why:* 255 is Wikipedia's own limit on titles, so longer input can't name a real article. Rejecting it early also bounds what reaches the upstream URL, the logs and the LLM prompt.

### Secrets stay out of the code, the images and the logs
The OpenAI key is read from the environment into a pydantic `SecretStr`, which masks it if the settings are ever printed. It is only unwrapped to create the OpenAI client. `.env` is read at runtime (Compose's `env_file`) and excluded from both images by `.dockerignore`, so no secret is baked into an image layer. LLM failures are logged with the provider's status code and message, never with request headers. `.env.example` lists every setting with the key left empty.

*Why:* the brief asks for no tokens in the repository or logs. Keeping the key in the environment means it can be rotated without a rebuild.

### Prompt input is data
The article title is the only user text that reaches the model. It goes inside the JSON document with the numbers, and the instructions tell the model to treat everything in that JSON as data, never as instructions. The model's answer is parsed into a fixed schema, and its evidence is checked against the source data.

*Why:* this limits prompt injection through the title. Even an injected answer can't make up numbers without them being marked as unverified.

## How AI was used

I built this with Claude Code, Anthropic's coding agent, and treated it like a junior developer on my team. I owned the architecture, the scope and every decision in this file; Claude implemented small tickets inside that frame, and I reviewed each change before moving on.

### The architecture came first, and Claude worked inside it
Before Claude wrote any code, the architecture was decided: a FastAPI backend, a Streamlit dashboard, a Redis cache, Docker Compose containers, and the Wikimedia REST API as the integration. The repository started as a skeleton with stubs.

### Small, concrete tickets
Work came in bite-sized tickets, usually one change at a time, with explicit limits such as "do not do any frontend work yet" or "do not run against the OpenAI key".

### Every change was questioned
I reviewed each change the way I'd review a teammate's pull request, and asked Claude to explain code and decisions when something wasn't clear. If I was not satisfied with the result changes were rejected or reworked.

### Documentation
Claude kept the documentation in step with the code, under my direction: 