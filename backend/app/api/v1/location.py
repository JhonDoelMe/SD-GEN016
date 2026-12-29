from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.app.api.deps import get_current_user
from backend.app.models.user import User
from backend.app.services.location_service import (
    get_alert_for_location,
    get_weather_for_location,
    reverse_geocode,
)

router = APIRouter(prefix="/location", tags=["Локація користувача"])


@router.get("/resolve")
async def resolve_user_location(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    current_user: User = Depends(get_current_user),
):
    """Resolve rounded coordinates to {city, district, region, country_code, is_ukraine}.

    Raw coordinates are never stored or logged.
    """
    info = await reverse_geocode(lat, lon)
    if not info:
        raise HTTPException(status_code=503, detail="Сервіс визначення локації тимчасово недоступний")
    return info


@router.get("/status-indicators")
async def get_user_location_status_indicators(
    city: Optional[str] = Query(default=None, max_length=120),
    region: Optional[str] = Query(default=None, max_length=100),
    district: Optional[str] = Query(default=None, max_length=120),
    force: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
):
    """Return weather and air-alert indicators for the user's confirmed location."""
    eff_city = (city or getattr(current_user, "alert_city", None) or "").strip()
    eff_region = (region or getattr(current_user, "alert_region", None) or "").strip()
    eff_district = (district or getattr(current_user, "alert_district", None) or "").strip()

    if not eff_city and not eff_region:
        raise HTTPException(status_code=400, detail="Локацію користувача не задано")

    weather = await get_weather_for_location(eff_city, eff_region, force=force)
    alert = await get_alert_for_location(eff_city, eff_region, force=force)
    return {
        "location": {
            "city": eff_city,
            "district": eff_district,
            "region": eff_region,
            "is_user_location": True,
        },
        "weather": weather,
        "alert": alert,
    }
