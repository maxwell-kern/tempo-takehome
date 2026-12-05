from typing import Annotated

from fastapi import APIRouter, Query

from backend.api.dependencies import WikimediaClientDep
from backend.api.errors import wikimedia_error_responses, wikimedia_errors
from backend.models.filters import Access, EditorType, FilterParams, ReaderAgent
from backend.models.metrics import PageEdit, PageViews


router = APIRouter(tags=["Metrics"])


@router.get(
    "/page_views",
    responses=wikimedia_error_responses(
        "No page views for this article and range. The article may not exist or be a redirect, "
        "or the dates fall outside the available data (2015-07-01 to yesterday)."
    ),
)
async def get_page_views(
    wikimedia_client: WikimediaClientDep,
    article: Annotated[
        str,
        Query(
            title="Wikipedia Article",
            description="The target wikipedia articles page name.",
            min_length=1,
            max_length=255
        )
    ],
    filter_query: Annotated[FilterParams, Query()],
    access: Annotated[Access, Query()] = "all-access",
    agent: Annotated[ReaderAgent, Query()] = "all-agents",
) -> list[PageViews]:
    """
    Page views for an English Wikipedia article, one entry per day or month.

    Both `start` and `end` are inclusive. Periods with no views are omitted.
    """
    with wikimedia_errors(
        "page views",
        article,
        filter_query,
        no_data_hint="Check the article title, or choose dates between 2015-07-01 and yesterday.",
    ):
        return await wikimedia_client.get_page_views(
            article=article,
            access=access,
            agent=agent,
            **filter_query.model_dump(),
        )


@router.get(
    "/page_edits",
    responses=wikimedia_error_responses(
        "No edits for this article and range. The article may have had no edits in the range, "
        "may not exist, or may be a redirect."
    ),
)
async def get_page_edits(
    wikimedia_client: WikimediaClientDep,
    article: Annotated[
        str,
        Query(
            title="Wikipedia Article",
            description="The target wikipedia articles page name.",
            min_length=1,
            max_length=255
        )
    ],
    filter_query: Annotated[FilterParams, Query()],
    agent: Annotated[EditorType, Query()] = "all-editor-types",
) -> list[PageEdit]:
    """
    Edit counts for an English Wikipedia article, one entry per day or month.

    `start` is inclusive and `end` is exclusive, as in Wikimedia's edits API: to include a
    day or month, set `end` to the day after it. Periods with no edits are omitted.
    """
    with wikimedia_errors(
        "edits",
        article,
        filter_query,
        no_data_hint="The article may have had no edits in this range, or the title may be wrong or a redirect.",
    ):
        return await wikimedia_client.get_page_edits(
            article=article,
            agent=agent,
            **filter_query.model_dump(),
        )
