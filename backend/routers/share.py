"""
routers/share.py — Обмін конфігурацією будинку за коротким кодом (ED-XXXX) та QR-кодом.
"""

import json
import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from database import ApplianceCatalog, House, HouseAppliance, SharedConfig, User
from schemas import serialize_house
from security import enforce_rate_limit, get_current_user, get_db, get_user_house

router = APIRouter(tags=["Поділитися конфігурацією та QR"])

SHARE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
SHARE_TTL_SECONDS = 60 * 60 * 24 * 14  # 14 днів


def _gen_share_code(db: Session) -> str:
    for _ in range(10):
        suffix = "".join(secrets.choice(SHARE_ALPHABET) for _ in range(4))
        code = f"ED-{suffix}"
        if not db.query(SharedConfig).filter(SharedConfig.code == code).first():
            return code
    return f"ED-{secrets.token_hex(3).upper()}"


def _cleanup_old_shares(db: Session) -> None:
    cutoff = int(time.time()) - SHARE_TTL_SECONDS
    db.query(SharedConfig).filter(SharedConfig.created_at < cutoff).delete(synchronize_session=False)


@router.post("/api/houses/{house_id}/share")
def create_house_share(
    house_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_current_user),
):
    """Створює короткий код (ED-XXXX) зі знімком поточного будинку та його приладів."""
    enforce_rate_limit(request, bucket="share_create", max_requests=30, window_seconds=60)
    house = get_user_house(db, house_id, current_user)
    _cleanup_old_shares(db)

    outage = json.loads(house.outage_hours) if isinstance(house.outage_hours, str) and house.outage_hours else []
    appliances_snap = []
    for ha in house.appliances:
        appliances_snap.append({
            "catalog_id": ha.catalog_id,
            "catalog_name": ha.catalog.name if ha.catalog else "",
            "custom_name": ha.custom_name,
            "custom_power": ha.custom_power,
            "quantity": ha.quantity,
            "schedule": json.loads(ha.schedule) if isinstance(ha.schedule, str) else ha.schedule,
            "enabled": bool(ha.enabled),
        })

    snapshot = {
        "name": house.name,
        "address": house.address or "",
        "voltage": house.voltage or 230.0,
        "amps": house.amps or 16.0,
        "day_rate": house.day_rate if house.day_rate is not None else 4.32,
        "night_rate": house.night_rate if house.night_rate is not None else 2.16,
        "outage_hours": outage,
        "monthly_budget_uah": float(house.monthly_budget_uah or 0.0),
        "appliances": appliances_snap,
    }

    code = _gen_share_code(db)
    rec = SharedConfig(
        code=code,
        title=house.name,
        payload=json.dumps(snapshot, ensure_ascii=False),
        created_at=int(time.time()),
    )
    db.add(rec)
    db.commit()

    return {
        "code": code,
        "title": house.name,
        "appliances_count": len(appliances_snap),
        "outage_hours_count": len(outage),
        "snapshot": snapshot,
    }


@router.get("/api/share/{code}")
def get_shared_config(code: str, db: Session = Depends(get_db)):
    """Повертає збережений знімок будинку за коротким кодом ED-XXXX."""
    norm = code.strip().upper()
    rec = db.query(SharedConfig).filter(SharedConfig.code == norm).first()
    if not rec:
        raise HTTPException(status_code=404, detail=f"Код «{norm}» не знайдено або термін його дії минув")
    snap = json.loads(rec.payload)
    return {
        "code": rec.code,
        "title": rec.title,
        "appliances_count": len(snap.get("appliances") or []),
        "outage_hours_count": len(snap.get("outage_hours") or []),
        "snapshot": snap,
    }


@router.post("/api/houses/{house_id}/import-share/{code}")
def import_shared_into_house(
    house_id: int,
    code: str,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_current_user),
):
    """Імпортує конфігурацію будинку (прилади, тарифи, ліміт, ГПВ) за кодом ED-XXXX у поточний будинок."""
    house = get_user_house(db, house_id, current_user)
    norm = code.strip().upper()
    rec = db.query(SharedConfig).filter(SharedConfig.code == norm).first()
    if not rec:
        raise HTTPException(status_code=404, detail=f"Код «{norm}» не знайдено")

    snap = json.loads(rec.payload)
    house.voltage = float(snap.get("voltage", 230.0))
    house.amps = float(snap.get("amps", 16.0))
    house.max_power_watt = house.voltage * house.amps
    house.day_rate = float(snap.get("day_rate", 4.32))
    house.night_rate = float(snap.get("night_rate", 2.16))
    house.outage_hours = json.dumps(snap.get("outage_hours") or [])
    house.monthly_budget_uah = float(snap.get("monthly_budget_uah") or 0.0)
    house.gpv_auto_sync = False

    catalog_by_id = {c.id: c for c in db.query(ApplianceCatalog).all()}
    catalog_by_name = {c.name: c for c in catalog_by_id.values()}

    db.query(HouseAppliance).filter(HouseAppliance.house_id == house_id).delete()
    for a in (snap.get("appliances") or [])[:50]:
        cat = catalog_by_id.get(a.get("catalog_id")) or catalog_by_name.get(a.get("catalog_name", ""))
        if not cat:
            continue
        sched = [int(h) for h in (a.get("schedule") or []) if 0 <= int(h) <= 23]
        if not sched:
            continue
        db.add(HouseAppliance(
            house_id=house_id,
            catalog_id=cat.id,
            custom_name=a.get("custom_name"),
            custom_power=a.get("custom_power"),
            quantity=max(1, int(a.get("quantity", 1))),
            schedule=json.dumps(sorted(set(sched))),
            enabled=bool(a.get("enabled", True)),
        ))

    db.commit()
    db.refresh(house)
    return serialize_house(house)
