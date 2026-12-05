## Future improvements

### Resolve redirect titles
**The problem:** Wikipedia redirects, such as *Einstein* for *Albert Einstein*, have page
views of their own (readers who arrived through the redirect), but edits are counted only
on the article they point to. So a redirect title loads with a few hundred views and an
edits 404. The dashboard and `/analyze` report it as an article with no edits, and its views
are a small fraction of the real article's. Common misspellings such as *Albert Einstien*
are often redirects too, so they behave the same way.

**What I'd do:** before fetching metrics, resolve each title through the Wikipedia Action
API (`action=query&redirects=1&titles=...`), which returns the target article's canonical
title. The resolved title would then be used for both page views and edits, and returned
to the caller so the dashboard can show "Einstein → Albert Einstein". Resolutions rarely
change, so they could be cached in Redis like the metrics. The same call would also fix
title capitalization, such as *albert einstein*.

**Why not now:** it adds a second upstream API, with its own errors, rate limits and
tests, and I didn't have time to build it properly. Until then, the dashboard's note on a
zero-edits article tells the user that the title may be a redirect.

### Support other Wikipedia languages
**Today:** the Wikimedia client puts `en.wikipedia.org` in every request URL, so the service
covers English Wikipedia only.

**What I'd do:** add a `project` parameter to every endpoint, limited to a fixed list of
supported projects (for example a `Literal` of `en.wikipedia.org`, `de.wikipedia.org`, ...),
and put it in the URL and the cache key. Because it goes into the upstream URL, it must be
an allowlist, never free text; an open value would bring back the path-injection risk that
title encoding closes. The dashboard would get a language selector, and `/analyze` would
compare articles within one project, or say so when they differ.

**Why not now:** one language keeps titles unambiguous and comparisons meaningful, and the
brief asks for one integration done well.

## Trade-offs

### `/analyze` fetches every article at once
**What I chose:** `/analyze` requests every article's page views and edits concurrently:
with five articles, ten requests to Wikimedia at the same moment.

**The cost:** Wikimedia answers bursts with 429, which `/analyze` turns into a 503 for the
whole request. In practice the dashboard has usually loaded the same data already, so most
of these requests are served from Redis and never reach Wikimedia.

**What I'd do:** cap concurrent Wikimedia requests with an `asyncio.Semaphore`, for
example four at a time, and retry a 429 once after its `Retry-After` wait before giving up.
A `WikimediaClient` is created for each request, so the semaphore would be created once in
the `lifespan` with the other shared clients and passed in like the cache. The routes
wouldn't change.

### Monthly `/analyze` with a mid-month end date
**What I chose:** `/analyze` passes the range to Wikimedia unchanged, apart from the
edits end-date shift, following the rule that the backend validates input but doesn't
adjust it.

**The cost:** with monthly granularity and an `end` in the middle of a month, page views
count the partial last month, but the edits API drops it. That month then shows views
with zero edits, which skews the edits series and its correlation. The dashboard never
sends such a range, because it widens monthly ranges to whole months first, but a direct
API caller can.

**What I'd do:** have `AnalysisRequest` reject a monthly range that doesn't start on the
first of a month and end on the last day of one, with a 422 that says so. That keeps the
backend validating rather than adjusting, and makes the rule visible in the API docs.
