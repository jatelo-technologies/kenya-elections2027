from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    username: str
    password: str
    totp: str | None = None


class Values(BaseModel):
    candidates: dict[str, int]
    total_valid: int
    rejected: int
    total_cast: int


class Checklist(BaseModel):
    signature_present: bool = False
    stamp_present: bool = False


class EntryIn(BaseModel):
    evidence_id: int
    values: Values
    checklist: Checklist


class AdjudicateIn(BaseModel):
    station_code: str
    values: Values
    checklist: Checklist
    reason: str = Field(min_length=3)


class ResolveIn(BaseModel):
    resolution: str = Field(min_length=3)


class CorrectIn(BaseModel):
    station_code: str
    values: Values
    reason: str = Field(min_length=3)


class AggregateIn(BaseModel):
    level: str
    name: str = ""
    official: dict
