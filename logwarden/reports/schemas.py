from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ReportText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
LineNumber = Annotated[int, Field(gt=0, strict=True)]


class Hypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    explanation: ReportText
    confidence: Literal["low", "medium", "high"]
    line_numbers: list[LineNumber] = Field(min_length=1, max_length=20)


class ReportDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assessment: Literal["hypotheses", "insufficient_evidence"]
    summary: ReportText
    hypotheses: list[Hypothesis] = Field(max_length=3)
    next_steps: list[ReportText] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def check_assessment(self):
        if bool(self.hypotheses) != (self.assessment == "hypotheses"):
            raise ValueError("The assessment and hypothesis list must agree")
        return self


class ReportResponse(ReportDraft):
    analyzed_line_numbers: list[int]
