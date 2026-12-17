from typing import Literal, Optional
from pydantic import BaseModel, Field


class IncidentReport(BaseModel):
    """The final report for a production incident, based only on the investigators' findings."""

    summary: str = Field(description="One or two sentences: what is broken, and since when (UTC).")

    affected_endpoints: list[str] = Field(
        description="Endpoints that are failing or slow, for example ['/payments']."
    )
    healthy_endpoints: list[str] = Field(
        description="Endpoints that are still working normally."
    )
    started_at: Optional[str] = Field(
        description="When the problem started, in UTC, like 2026-12-16T08:52:33. None if unknown."
    )

    category: Literal["bad_deploy", "external_dependency", "infrastructure", "slow_database", "unknown"] = Field(
        description=(
            "bad_deploy: our own recent code change. "
            "external_dependency: a service outside our app, like the payment provider. "
            "infrastructure: our own database, cache or servers are down. "
            "slow_database: our database queries are slow."
        )
    )
    root_cause: str = Field(description="The root cause, in plain words.")

    caused_by_deploy: bool = Field(description="True only if a recent deploy of ours caused this.")
    suspect_commit: Optional[str] = Field(
        description="Short commit ID of the deploy that caused it. Only fill this if caused_by_deploy is true."
    )
    should_roll_back: bool = Field(
        description="True only if rolling back suspect_commit would fix the problem."
    )

    evidence: list[str] = Field(description="One fact per item, each taken from the findings.")
    recommended_actions: list[str] = Field(description="What to do next, most important first.")
    confidence: Literal["low", "medium", "high"]