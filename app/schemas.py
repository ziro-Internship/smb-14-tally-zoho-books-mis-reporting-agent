"""Structured outputs for the LLM (Day 8).

The Supervisor must return a RoutingDecision and the Commentary Writer a Commentary.
Pydantic checks every field, so an invalid category or a route that breaks the rules
(for example routing straight to send_report) is rejected instead of being acted on.
"""
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class TaskType(str, Enum):
    AD_HOC_QA = "AD_HOC_QA"          # a question about the sales data
    MIS_REPORT = "MIS_REPORT"        # prepare (and later, after approval, send) the MIS report
    CLARIFICATION = "CLARIFICATION"  # too vague to act on: ask the user
    ERROR = "ERROR"                  # can't be done safely or with this data


NextAction = Literal["sql_agent", "data_collection", "ask_user", "report_error"]
# send_report is deliberately not here: the Supervisor can never route straight to sending.
RoutableTool = Literal["run_sql", "compute_kpis", "make_chart", "generate_mis_pdf"]

# The only valid combinations (DESIGN.md section 4).
ROUTES: dict[TaskType, tuple[str, set]] = {
    TaskType.AD_HOC_QA: ("sql_agent", {"run_sql", "compute_kpis"}),
    TaskType.MIS_REPORT: ("data_collection", {"compute_kpis", "make_chart", "generate_mis_pdf"}),
    TaskType.CLARIFICATION: ("ask_user", {None}),
    TaskType.ERROR: ("report_error", {None}),
}


class RoutingDecision(BaseModel):
    """The Supervisor's routing decision for one request."""

    model_config = ConfigDict(extra="forbid")

    task_type: TaskType = Field(description="AD_HOC_QA, MIS_REPORT, CLARIFICATION or ERROR.")
    reasoning: str = Field(min_length=1, max_length=500, description="One or two sentences on why.")
    next_action: NextAction = Field(description="The worker that handles the request next.")
    required_tool: RoutableTool | None = Field(
        default=None, description="The first tool that worker needs, or null for CLARIFICATION and ERROR.")
    clarification_needed: bool = Field(default=False, description="True only for CLARIFICATION.")
    clarification_question: str | None = Field(
        default=None, max_length=300, description="The question to ask the user, only for CLARIFICATION.")

    @model_validator(mode="after")
    def check_route(self) -> "RoutingDecision":
        action, tools = ROUTES[self.task_type]
        if self.next_action != action:
            raise ValueError(f"{self.task_type.value} must go to next_action '{action}', not '{self.next_action}'.")
        if self.required_tool not in tools:
            raise ValueError(f"{self.task_type.value} cannot use required_tool {self.required_tool!r}.")
        asking = self.task_type is TaskType.CLARIFICATION
        if self.clarification_needed != asking:
            raise ValueError("clarification_needed must be true for CLARIFICATION and false otherwise.")
        if asking and not (self.clarification_question or "").strip():
            raise ValueError("A CLARIFICATION decision needs a clarification_question.")
        return self


class SqlPlan(BaseModel):
    """The SQL Agent's query for a question no fixed template covers (Day 9). run_sql still
    validates it; this schema only checks its shape."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=4000, description="One read-only SELECT with :named placeholders.")
    params: dict[str, str | int | float] = Field(default_factory=dict, description="Values for the placeholders.")
    explanation: str = Field(min_length=1, max_length=300, description="One sentence on what the query fetches.")


class Commentary(BaseModel):
    """The Commentary Writer's explanation of tool results. Contains no figures of its own."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=1200, description="2 to 4 sentences.")
    key_observations: list[str] = Field(default_factory=list, max_length=5,
                                        description="Up to 5 points, each from a specific tool result.")
    missing_information: list[str] = Field(default_factory=list,
                                           description="What could not be calculated or is not in the data, and why.")
    recommendations: list[str] = Field(default_factory=list, max_length=3,
                                       description="Up to 3 practical next steps, with no new numbers.")

    def as_text(self) -> str:
        """Plain text for the PDF summary or a chat reply."""
        parts = [self.summary]
        if self.key_observations:
            parts.append("Key observations: " + " ".join(f"- {o}" for o in self.key_observations))
        if self.missing_information:
            parts.append("Not available: " + " ".join(f"- {m}" for m in self.missing_information))
        if self.recommendations:
            parts.append("Next steps: " + " ".join(f"- {r}" for r in self.recommendations))
        return "\n".join(parts)
