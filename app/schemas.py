from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field

IntentLabel = Literal["DAT_HANG", "SUA_DON", "HUY_DON", "HOI_THONG_TIN", "KHAC"]
EntityLabel = Literal["SP", "MA", "MAU", "SIZE", "SL", "SDT", "DIA_CHI"]
OrderAction = Literal[
    "DRAFT_CREATED",
    "DRAFT_UPDATED",
    "ORDER_CANCELLED",
    "NEEDS_INFO",
    "NO_ORDER",
    "NO_DRAFT_TO_MODIFY",
    "NO_DRAFT_TO_CANCEL",
]


class EntitySpan(BaseModel):
    nhan: EntityLabel
    text: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class OrderItem(BaseModel):
    san_pham: str | None = None
    ma: str | None = None
    mau: str | None = None
    size: str | None = None
    so_luong: int = Field(default=1, ge=1)


class PipelinePrediction(BaseModel):
    comment_id: str
    user_id: str
    intent: IntentLabel
    entities: list[EntitySpan] = Field(default_factory=list)
    items: list[OrderItem] = Field(default_factory=list)
    sdt: str | None = None
    dia_chi: str | None = None
    thieu: list[str] = Field(default_factory=list)

    def to_spec_dict(self) -> dict:
        """Return strictly the 8 specification keys from the hackathon PDF."""
        return {
            "comment_id": self.comment_id,
            "user_id": self.user_id,
            "intent": self.intent,
            "entities": [e.model_dump() for e in self.entities],
            "items": [it.model_dump() for it in self.items],
            "sdt": self.sdt,
            "dia_chi": self.dia_chi,
            "thieu": list(self.thieu),
        }


class PipelineMetadata(BaseModel):
    raw_text: str
    normalized_text: str
    intent_confidence: float
    user_name: str | None = None
    comment_timestamp: str | None = None
    suggested_question: str | None = None
    order_action: OrderAction = "NO_ORDER"
    draft_order_id: str | None = None
    warning: str | None = None


class AnalyzeResponse(BaseModel):
    prediction: PipelinePrediction
    metadata: PipelineMetadata


PipelineResult = AnalyzeResponse
