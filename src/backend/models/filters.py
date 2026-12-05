from typing import Annotated, Literal
from datetime import date
from pydantic import BaseModel, model_validator, PlainSerializer

WikipediaDate = Annotated[
    date,
    PlainSerializer(lambda d: d.strftime("%Y%m%d"), return_type=str)
]

# Path segments accepted by the Wikimedia pageviews and edits APIs.
Access = Literal["all-access", "desktop", "mobile-app", "mobile-web"]
ReaderAgent = Literal["all-agents", "user", "spider", "automated"]
EditorType = Literal["all-editor-types", "anonymous", "group-bot", "name-bot", "user"]


class FilterParams(BaseModel):
    """Time range and granularity for a metrics query. Dates serialize as `YYYYMMDD`."""

    granularity: Literal["daily", "monthly"] = "monthly"
    start: WikipediaDate
    end: WikipediaDate

    @model_validator(mode="after")
    def validate_date_range(self) -> "FilterParams":
        """Reject ranges where `start` falls after `end`."""
        if self.start > self.end:
            raise ValueError("end must be greater than or equal to start.")
        return self
