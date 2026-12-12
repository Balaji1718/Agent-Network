from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AgentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["ENGAGED", "IGNORED", "COMMENT"]
    comment: str = Field(max_length=4000)

    @model_validator(mode="after")
    def comment_matches_action(self):
        if (self.action == "COMMENT") != bool(self.comment.strip()):
            raise ValueError("A comment is required only for the COMMENT action.")
        return self
