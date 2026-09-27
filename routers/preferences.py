"""用户偏好接口（user_preferences 表）。

偏好会在 ``/chat`` 时注入系统提示词，实现「记住用户习惯」的个性化应答。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db
from models import UserPreference

router = APIRouter(prefix="/preferences", tags=["preferences"])


class PreferenceItem(BaseModel):
    user_id: str = Field(default="U001", description="用户 ID")
    key: str = Field(..., min_length=1, description="偏好项名称")
    value: str = Field(default="", description="偏好值")


@router.get("", summary="读取用户偏好")
def read_preferences(
    user_id: str = Query(default="U001"),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    rows = db.query(UserPreference).filter(UserPreference.user_id == user_id).all()
    return {row.key: row.value for row in rows}


@router.put("", summary="新增或更新一条偏好")
def upsert_preference(
    payload: PreferenceItem,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    key = payload.key.strip()
    if not key:
        raise HTTPException(status_code=422, detail="偏好项名称不能为空")

    row = (
        db.query(UserPreference)
        .filter(UserPreference.user_id == payload.user_id, UserPreference.key == key)
        .one_or_none()
    )
    if row is None:
        db.add(UserPreference(user_id=payload.user_id, key=key, value=payload.value))
    else:
        row.value = payload.value
    db.commit()
    return {"user_id": payload.user_id, key: payload.value}
