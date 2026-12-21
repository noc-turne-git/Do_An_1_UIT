"""One account-scoped store for Saved Places HTTP and chat."""
from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db.models import PlaceRecord, ProfileRecord, SavedPlaceRecord


def filtered_places(q, category, area_id):
    query = select(PlaceRecord).where(PlaceRecord.source.is_distinct_from('mock'))
    if q:
        query = query.where(or_(PlaceRecord.name.icontains(q, autoescape=True),
                                PlaceRecord.address.icontains(q, autoescape=True)))
    if category:
        query = query.where(or_(PlaceRecord.category == category, PlaceRecord.primary_taxonomy == category,
                                PlaceRecord.taxonomy_tags.any(category)))
    if area_id:
        query = query.where(PlaceRecord.area_id == area_id)
    return query


class SavedPlaces:
    def __init__(self, session, user_id):
        self.session = session
        self.user_id = user_id

    def allowed(self, *, lock=False):
        query = select(ProfileRecord.preferences).where(ProfileRecord.id == self.user_id)
        preferences = self.session.scalar(query.with_for_update() if lock else query)
        return isinstance(preferences, dict) and preferences.get('longTermMemory', True) is True

    def list(self, *, q=None, category=None, area_id=None, limit=50, offset=0):
        query = filtered_places(q, category, area_id).join(SavedPlaceRecord).add_columns(SavedPlaceRecord)
        return self.session.execute(query.where(SavedPlaceRecord.user_id == self.user_id)
            .order_by(SavedPlaceRecord.saved_at.desc(), PlaceRecord.place_id).limit(limit).offset(offset)).all()

    def matching_ids(self, candidate_ids):
        return frozenset(self.session.scalars(select(SavedPlaceRecord.place_id).where(
            SavedPlaceRecord.user_id == self.user_id, SavedPlaceRecord.place_id.in_(candidate_ids))))

    def get(self, place_id):
        return self.session.get(SavedPlaceRecord, (self.user_id, place_id), populate_existing=True)

    def add(self, place_id, note=None):
        return self.session.scalar(insert(SavedPlaceRecord).values(user_id=self.user_id, place_id=place_id, note=note)
            .on_conflict_do_nothing().returning(SavedPlaceRecord.place_id)) is not None

    def update(self, place_id, note, revision):
        changed = SavedPlaceRecord.note.is_distinct_from(note)
        return self.session.scalar(update(SavedPlaceRecord).where(
            SavedPlaceRecord.user_id == self.user_id, SavedPlaceRecord.place_id == place_id,
            SavedPlaceRecord.revision == revision).values(
                note=note,
                updated_at=case((changed, func.now()), else_=SavedPlaceRecord.updated_at),
                revision=case((changed, func.gen_random_uuid()), else_=SavedPlaceRecord.revision),
            ).returning(SavedPlaceRecord.place_id)) is not None

    def delete(self, place_id, revision=None):
        query = delete(SavedPlaceRecord).where(SavedPlaceRecord.user_id == self.user_id,
                                              SavedPlaceRecord.place_id == place_id)
        if revision is not None:
            query = query.where(SavedPlaceRecord.revision == revision)
        return self.session.scalar(query.returning(SavedPlaceRecord.place_id)) is not None
