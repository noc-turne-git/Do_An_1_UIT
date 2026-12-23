"""Public discovery of places from the existing Travelio catalog."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ai.agents.destination.catalog import AREA_CITIES
from app.db.session import get_session
from app.repositories.place_catalog import discover_places
from shared.taxonomy import TERMS

router = APIRouter(prefix='/api/v1/places', tags=['Places'])


class DiscoveryPlace(BaseModel):
    id: str
    name: str
    category: str
    city: str
    address: str | None
    rating: float | None
    latitude: float
    longitude: float
    distance_km: float | None
    photos: dict | list | None = None


class DiscoveryView(BaseModel):
    city: str | None
    places: list[DiscoveryPlace]


@router.get('/discover', response_model=DiscoveryView)
def discover(
    city: str | None = Query(None, min_length=1, max_length=200),
    latitude: float | None = Query(None, ge=-90, le=90),
    longitude: float | None = Query(None, ge=-180, le=180),
    limit: int = Query(8, ge=1, le=20),
    session: Session = Depends(get_session),
):
    city = city.strip() if city else None
    if city:
        if latitude is not None or longitude is not None:
            raise HTTPException(422, 'Choose a city or coordinates')
    elif latitude is None or longitude is None:
        raise HTTPException(422, 'A city or both coordinates are required')
    label, rows = discover_places(session, city=city, latitude=latitude, longitude=longitude, limit=limit)
    return DiscoveryView(city=label, places=[
        DiscoveryPlace(
            id=row['place_id'], name=row['name'], city=AREA_CITIES.get(row['area_id'], row['area_id'] or ''),
            category=TERMS.get(row['primary_taxonomy'], ('', row['primary_taxonomy'] or 'Place', ()))[1],
            address=row['address'], rating=row['rating'], latitude=row['latitude'], longitude=row['longitude'],
            distance_km=row['distance_km'], photos=row['photos'],
        )
        for row in rows
    ])
