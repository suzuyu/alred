"""Provider-independent decisions for a free question. No tool dispatch."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


Purpose = Literal[
    "help",
    "improve",
    "survey",
    "checklist",
    "investigate",
    "inspect",
    "compare",
    "collect",
]


class Intent(BaseModel):
    """One primary objective and independent requests, without evidence or identifiers."""

    model_config = ConfigDict(strict=True, extra="forbid")
    route: Literal[Purpose, "clarify"]
    additional: list[Purpose] = Field(max_length=7)
    remediation: bool
    collection: Literal["requested", "excluded", "unspecified"]
    clarification: Literal["none", "source", "target", "purpose", "unsupported"]

    @model_validator(mode="after")
    def consistent_intent(self):
        routes = [self.route, *self.additional]
        if len(set(routes)) != len(routes):
            raise ValueError
        if (self.route == "clarify") != (self.clarification != "none"):
            raise ValueError
        if ("collect" in routes) != (self.collection == "requested"):
            raise ValueError
        if self.clarification == "source" and self.collection != "unspecified":
            raise ValueError
        return self
