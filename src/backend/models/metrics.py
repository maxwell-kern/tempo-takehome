from datetime import date

from pydantic import BaseModel, Field


class PageViews(BaseModel):
    """Views of one article in one period, as returned by Wikimedia."""

    project: str
    article: str
    granularity: str
    timestamp: str
    access: str
    agent: str
    views: int

    @property
    def period(self) -> date:
        """The first day of the period, parsed from Wikimedia's `YYYYMMDDHH` timestamp."""
        return date.fromisoformat(self.timestamp[:8])

class PageEdit(BaseModel):
    """Number of edits to an article in one period."""

    timestamp: str
    edits: int

    @property
    def period(self) -> date:
        """The first day of the period, parsed from Wikimedia's ISO 8601 timestamp."""
        return date.fromisoformat(self.timestamp[:10])

class PageEdits(BaseModel):
    """An article's edit series for one editor type, as returned by Wikimedia (hyphenated keys)."""

    project: str
    editor_type: str = Field(alias="editor-type")
    page_title: str = Field(alias="page-title")
    granularity: str
    results: list[PageEdit]
