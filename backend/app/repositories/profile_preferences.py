"""Account-scoped locked access to the canonical profile."""
from sqlalchemy import select

from app.db.models import ProfileRecord


class ProfilePreferences:
    def __init__(self, session, user_id):
        self.session = session
        self.user_id = user_id

    def get(self, *, lock=False):
        query = select(ProfileRecord).where(ProfileRecord.id == self.user_id)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(query)

    def read_subset(self, keys, *, lock=False):
        """Read only fields owned by the current memory task."""
        preferences = ProfileRecord.preferences
        columns = [preferences[key].label(key) for key in keys]
        metadata = preferences['_travel_preferences']
        query = select(*columns, preferences['longTermMemory'].label('longTermMemory'),
                       preferences.has_key('longTermMemory').label('memory_present'),
                       metadata['items'].label('item_metadata'),
                       metadata['confirmed_during_review'].label('confirmed_during_review')).where(ProfileRecord.id == self.user_id)
        if lock:
            query = query.with_for_update()
        row = self.session.execute(query).mappings().first()
        if row is None or row['memory_present'] and row['longTermMemory'] is not True:
            return None
        return {**{key: row[key] for key in keys if row[key] is not None},
                '_travel_preferences': {'items': row['item_metadata'] or {},
                                        'confirmed_during_review': row['confirmed_during_review'] or {}}}
