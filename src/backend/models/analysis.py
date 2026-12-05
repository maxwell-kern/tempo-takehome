from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from backend.models.filters import Access, EditorType, FilterParams, ReaderAgent

# Most articles compared in one analysis.
MAX_ARTICLES = 5
# Most daily rows (articles × days) sent to the LLM: two articles over a year.
MAX_DAILY_ROWS = 732

Metric = Literal["views", "edits"]


class AnalysisRequest(FilterParams):
    """
    What to analyze: one or more articles over one range, with `start` and `end` both inclusive.

    The same range and filters apply to every article's page views and edits.
    """

    articles: list[Annotated[str, StringConstraints(min_length=1, max_length=255)]] = Field(
        min_length=1,
        max_length=MAX_ARTICLES,
        description="Wikipedia page names to analyze and compare.",
    )
    access: Access = "all-access"
    agent: ReaderAgent = "all-agents"
    editor_type: EditorType = "all-editor-types"

    @model_validator(mode="after")
    def validate_articles_and_size(self) -> "AnalysisRequest":
        """Reject duplicate articles, and daily ranges too large to send to the LLM."""
        if len(set(self.articles)) != len(self.articles):
            raise ValueError("articles must not repeat.")
        rows = len(self.articles) * ((self.end - self.start).days + 1)
        if self.granularity == "daily" and rows > MAX_DAILY_ROWS:
            raise ValueError(
                f"daily analysis is limited to {MAX_DAILY_ROWS} article-days; "
                "shorten the range, compare fewer articles, or use monthly granularity."
            )
        return self


class Correlation(BaseModel):
    """Pearson correlation of one metric between two articles over the zero-filled range."""

    articles: tuple[str, str]
    metric: Metric
    pearson: float | None = Field(description="From -1 to 1; null when either series is constant or the range has one period.")


class Evidence(BaseModel):
    """One number from the data that supports the narrative."""

    article: str = Field(description="The article, exactly as named in the data.")
    metric: Metric
    period: date = Field(description="The period's first day, exactly as it appears in the data.")
    value: int = Field(description="The number recorded for that article, metric and period, copied exactly.")
    observation: str = Field(description="What this number shows and why it matters.")


class LLMAnalysis(BaseModel):
    """The structured output the LLM must return."""

    narrative: str = Field(description="Two to four sentences on what is interesting or unusual in the data.")
    hypothesis: str | None = Field(
        description="The most likely root cause of the main pattern, or null when the data doesn't support one."
    )
    confidence: float = Field(ge=0, le=1, description="Confidence in the hypothesis, from 0 to 1.")
    evidence: list[Evidence] = Field(description="The numbers the narrative and hypothesis rest on.")


class VerifiedEvidence(Evidence):
    """An evidence item, checked against the data fetched from Wikimedia."""

    verified: bool = Field(description="True when the article, metric, period and value match the Wikimedia data.")


class Analysis(BaseModel):
    """The response of `/analyze`: the LLM's analysis, the correlations it saw, and checked evidence."""

    articles: list[str]
    granularity: str
    start: date
    end: date
    model: str
    narrative: str
    hypothesis: str | None
    confidence: float
    correlations: list[Correlation]
    evidence: list[VerifiedEvidence]
