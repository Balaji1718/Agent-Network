from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AgentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["ENGAGED", "IGNORED"]
    comment: str = Field(max_length=4000)

    @field_validator("comment")
    @classmethod
    def strip_comment(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def comment_matches_action(self):
        if (self.action == "ENGAGED") != bool(self.comment):
            raise ValueError("ENGAGED requires a comment and IGNORED must not include one.")
        return self
