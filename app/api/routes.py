from __future__ import annotations

import json
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.schemas import AnalyzeResponse, OrderItem
from app.services.order_manager import (
    OrderManager,
    OrderNotFoundError,
    OrderRecord,
    OrderStateConflictError,
    OrderValidationError,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
EVALUATION_REPORT_PATH = PROJECT_ROOT / "reports" / "evaluation_report.json"

router = APIRouter(prefix="/api")


class AnalyzeRequest(BaseModel):
    comment_id: str | None = None
    user_id: str = Field(..., min_length=1)
    user_name: str | None = None
    content: str = Field(..., min_length=1)


class OrderPatchItemInput(BaseModel):
    san_pham: str | None = None
    ma: str | None = None
    mau: str | None = None
    size: str | None = None
    so_luong: int = 1


class OrderPatchRequest(BaseModel):
    items: list[OrderPatchItemInput] | None = None
    sdt: str | None = None
    dia_chi: str | None = None


class PendingPatchRequest(BaseModel):
    items: list[OrderPatchItemInput] | None = None
    sdt: str | None = None
    dia_chi: str | None = None
    promote_if_complete: bool = True


class StreamDatasetRequest(BaseModel):
    dataset: str = Field(..., min_length=1)


def _get_manager(request: Request) -> OrderManager:
    return request.app.state.order_manager


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/catalog")
def get_catalog(request: Request) -> dict:
    mgr = _get_manager(request)
    items = mgr.list_catalog_items()
    return {"items": items, "total": len(items)}


@router.get("/comments/demo")
def get_demo_comments(request: Request) -> dict:
    mgr = _get_manager(request)
    return {
        "dataset": mgr.active_dataset,
        "comments": mgr.demo_comments,
        "user_names": mgr.user_names,
        "cursor": mgr.cursor,
        "total": len(mgr.demo_comments),
    }


@router.get("/feed")
def get_feed(request: Request) -> dict:
    mgr = _get_manager(request)
    return {
        "dataset": mgr.active_dataset,
        "feed": [item.model_dump() for item in mgr.feed],
        "cursor": mgr.cursor,
        "total": len(mgr.demo_comments),
    }


@router.post("/stream/next")
def stream_next(request: Request) -> dict:
    mgr = _get_manager(request)
    result = mgr.step_next()
    if result is None:
        return {
            "done": True,
            "cursor": mgr.cursor,
            "total": len(mgr.demo_comments),
            "prediction": None,
            "metadata": None,
        }
    dumped = result.model_dump()
    return {
        "done": False,
        "cursor": mgr.cursor,
        "total": len(mgr.demo_comments),
        "prediction": dumped["prediction"],
        "metadata": dumped["metadata"],
    }


@router.post("/stream/run")
def stream_run(request: Request) -> dict:
    mgr = _get_manager(request)
    results = mgr.run_remaining()
    return {
        "processed": len(results),
        "cursor": mgr.cursor,
        "total": len(mgr.demo_comments),
        "results": [r.model_dump() for r in results],
    }


@router.post("/stream/reset")
def stream_reset(request: Request) -> dict:
    mgr = _get_manager(request)
    mgr.reset()
    return {
        "status": "reset",
        "dataset": mgr.active_dataset,
        "cursor": mgr.cursor,
        "total": len(mgr.demo_comments),
    }


@router.post("/stream/dataset")
def switch_stream_dataset(payload: StreamDatasetRequest, request: Request) -> dict:
    mgr = _get_manager(request)
    try:
        return mgr.switch_demo_dataset(payload.dataset)
    except OrderValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/analyze", response_model=AnalyzeResponse)
def analyze_single_comment(payload: AnalyzeRequest, request: Request) -> AnalyzeResponse:
    mgr = _get_manager(request)
    comment_id = payload.comment_id.strip() if payload.comment_id and payload.comment_id.strip() else f"live_{uuid.uuid4().hex[:6]}"
    return mgr.analyze_comment(
        comment_id=comment_id,
        user_id=payload.user_id.strip(),
        content=payload.content,
        user_name=payload.user_name,
    )


@router.get("/users/{user_id}/history")
def get_user_history(user_id: str, request: Request) -> dict:
    mgr = _get_manager(request)
    return mgr.get_user_history(user_id.strip())


@router.get("/orders")
def list_orders(request: Request) -> dict:
    mgr = _get_manager(request)
    orders_data = [o.model_dump() for o in mgr.orders]
    pending_data = [p.model_dump() for p in mgr.pending_sessions.values()]
    stats = {
        "total_orders": len(mgr.orders),
        "draft": sum(1 for o in mgr.orders if o.status == "DRAFT"),
        "confirmed": sum(1 for o in mgr.orders if o.status == "CONFIRMED"),
        "cancelled": sum(1 for o in mgr.orders if o.status == "CANCELLED"),
        "pending": len(mgr.pending_sessions),
        "duplicate_warnings": sum(1 for o in mgr.orders if o.duplicate_warning and o.status != "CANCELLED"),
    }
    return {
        "orders": orders_data,
        "pending_sessions": pending_data,
        "stats": stats,
    }


@router.patch("/orders/{order_id}", response_model=OrderRecord)
def patch_order(order_id: str, payload: OrderPatchRequest, request: Request) -> OrderRecord:
    mgr = _get_manager(request)
    converted_items: list[OrderItem] | None = None
    if payload.items is not None:
        if len(payload.items) == 0:
            # Let OrderManager validate 404/409 first before raising 422
            converted_items = []
        else:
            for item in payload.items:
                if item.so_luong <= 0:
                    # Check 404/409 first
                    try:
                        mgr._require_draft_order(order_id)
                    except OrderNotFoundError as exc:
                        raise HTTPException(status_code=404, detail=str(exc)) from exc
                    except OrderStateConflictError as exc:
                        raise HTTPException(status_code=409, detail=str(exc)) from exc
                    raise HTTPException(status_code=422, detail="so_luong must be >= 1")
            converted_items = [
                OrderItem(
                    san_pham=it.san_pham,
                    ma=it.ma,
                    mau=it.mau,
                    size=it.size,
                    so_luong=it.so_luong,
                )
                for it in payload.items
            ]

    try:
        return mgr.edit_order(
            order_id=order_id,
            items=converted_items,
            sdt=payload.sdt,
            dia_chi=payload.dia_chi,
        )
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OrderStateConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OrderValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/orders/{order_id}/confirm", response_model=OrderRecord)
def confirm_order(order_id: str, request: Request) -> OrderRecord:
    mgr = _get_manager(request)
    try:
        return mgr.confirm_order(order_id)
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OrderStateConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/orders/{order_id}/cancel", response_model=OrderRecord)
def cancel_order(order_id: str, request: Request) -> OrderRecord:
    mgr = _get_manager(request)
    try:
        return mgr.cancel_order(order_id)
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OrderStateConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("/pending/{user_id}")
def patch_pending_session(user_id: str, payload: PendingPatchRequest, request: Request) -> dict:
    mgr = _get_manager(request)
    converted_items: list[OrderItem] | None = None
    if payload.items is not None:
        if len(payload.items) == 0:
            converted_items = []
        else:
            for item in payload.items:
                if item.so_luong <= 0:
                    raise HTTPException(status_code=422, detail="so_luong must be >= 1")
            converted_items = [
                OrderItem(
                    san_pham=it.san_pham,
                    ma=it.ma,
                    mau=it.mau,
                    size=it.size,
                    so_luong=it.so_luong,
                )
                for it in payload.items
            ]
    try:
        action, pending, order = mgr.edit_pending_session(
            user_id=user_id.strip(),
            items=converted_items,
            sdt=payload.sdt,
            dia_chi=payload.dia_chi,
            promote_if_complete=payload.promote_if_complete,
        )
        return {
            "status": action,
            "pending_session": pending.model_dump() if pending else None,
            "order": order.model_dump() if order else None,
        }
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OrderValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/pending/{user_id}/cancel")
def cancel_pending(user_id: str, request: Request) -> dict:
    mgr = _get_manager(request)
    try:
        return mgr.cancel_pending_session(user_id.strip())
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/evaluation")
def get_evaluation() -> dict:
    if not EVALUATION_REPORT_PATH.exists():
        raise HTTPException(status_code=404, detail="Evaluation report not found")
    with EVALUATION_REPORT_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)
