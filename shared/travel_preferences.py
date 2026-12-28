"""Typed paths and read-only projection of Travelio's onboarding preferences."""
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator


@dataclass(frozen=True)
class PreferencePath:
    overlay: str
    choices: tuple[str, ...] = ()
    multiple: bool = False
    other: str | None = None
    text_limit: int = 0


PATHS = {
    'travelStyle.companions': PreferencePath('Travel party', ('Solo', 'Couple', 'Family', 'Friends'), True),
    'travelStyle.budget': PreferencePath('Budget', ('$ On a budget', '$$ Sensibly priced', '$$$ Upscale', '$$$$ Luxury')),
    'travelStyle.splurges': PreferencePath('Budget', ('Stay', 'Restaurants', 'Experiences', 'Other'), True, 'other'),
    'accommodation.styles': PreferencePath('Accommodation', ('Luxury hotels', 'Boutique hotels', 'Bed & breakfasts', 'Budget-friendly hotels', 'Hostels', 'Campgrounds', 'Eco-lodges', 'Inns', 'Resorts', 'Motels', 'Short-term rentals', 'Other'), True, 'styleOther'),
    'accommodation.loyaltyPrograms': PreferencePath('Accommodation', ('Marriott Bonvoy', 'Hilton Honors', 'World of Hyatt', 'IHG One Rewards', 'Wyndham Rewards', 'Choice Privileges', 'Accor Live Limitless (ALL)', 'Best Western Rewards', 'GHA Discovery', 'Other'), True, 'loyaltyOther'),
    'foodPreferences.restaurants': PreferencePath('Food', ('Fine dining & gourmet', 'Local street food', 'Cafes/bistros', 'Family restaurants', 'Vegetarian / vegan eateries', 'Food trucks', 'Ethnic cuisine', 'Farm-to-table', 'Fast casual', 'Pub / tavern food', 'Bakeries', 'Coffee shops', 'Other'), True, 'restaurantOther'),
    'foodPreferences.dietaryRestrictions': PreferencePath('Food', ('Gluten-free', 'Dairy-free', 'Vegetarian', 'Vegan', 'Pescatarian', 'Halal', 'Kosher', 'Other'), True, 'dietaryOther'),
    'wrappingUp.activities': PreferencePath('Interests', ('Outdoors', 'Live music', 'Art & museums', 'Bars & nightlife', 'Sports games', 'Fitness', 'Shopping', 'Movies & theater', 'Comedy shows', 'Wellness & spa', 'Other'), True, 'other'),
    'wrappingUp.notes': PreferencePath('Interests', text_limit=2000),
    'nextTrip': PreferencePath(''),
}
# Vietnamese names of the interests that chat can list in a question.
INTEREST_LABELS = {
    'Outdoors': 'Hoạt động ngoài trời', 'Live music': 'Nhạc sống', 'Art & museums': 'Nghệ thuật và bảo tàng',
    'Bars & nightlife': 'Quán bar và vui chơi về đêm', 'Sports games': 'Xem thi đấu thể thao',
    'Fitness': 'Tập luyện thể thao', 'Shopping': 'Mua sắm', 'Movies & theater': 'Phim ảnh và sân khấu',
    'Comedy shows': 'Chương trình hài', 'Wellness & spa': 'Chăm sóc sức khỏe và spa',
    'Fine dining & gourmet': 'Ẩm thực cao cấp', 'Local street food': 'Ẩm thực đường phố',
    'Cafes/bistros': 'Quán cà phê hoặc quán ăn nhỏ', 'Family restaurants': 'Nhà hàng gia đình',
    'Vegetarian / vegan eateries': 'Quán chay hoặc thuần chay', 'Food trucks': 'Xe bán đồ ăn',
    'Ethnic cuisine': 'Ẩm thực các dân tộc', 'Farm-to-table': 'Ẩm thực từ nông trại',
    'Fast casual': 'Quán ăn nhanh chất lượng', 'Pub / tavern food': 'Đồ ăn tại quán bia',
    'Bakeries': 'Tiệm bánh', 'Coffee shops': 'Quán cà phê',
}
Path = Literal['travelStyle.companions', 'travelStyle.budget', 'travelStyle.splurges',
               'accommodation.styles', 'accommodation.loyaltyPrograms', 'foodPreferences.restaurants',
               'foodPreferences.dietaryRestrictions', 'wrappingUp.activities', 'wrappingUp.notes', 'nextTrip']
Group = Literal['travelStyle', 'accommodation', 'foodPreferences', 'wrappingUp', 'nextTrip']
GROUPS = frozenset(path.split('.')[0] for path in PATHS)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


def checked_text(value: str, limit: int, *, empty=False) -> str:
    if not isinstance(value, str) or '\x00' in value or len(value) > limit or (not empty and not value.strip()):
        raise ValueError(f'Expected text up to {limit} characters')
    return value


class OtherValue(StrictModel):
    option: Literal['Other']
    text: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator('text')
    @classmethod
    def check_text(cls, value):
        return checked_text(value, 500)


Count = Annotated[int, Field(ge=0, le=99)]


class NextTripFields(StrictModel):
    hasTrip: bool | None = None
    description: str = ''
    destination: str = ''
    destinations: list[str] | None = None
    dateMode: Literal['dates', 'flexible'] | None = None
    startDate: str = ''
    endDate: str = ''
    flexibleDays: Annotated[int, Field(ge=1, le=365)] | None = None
    flexibleMonths: list[str] | None = None
    adults: Count = 0
    children: Count = 0
    infants: Count | None = None
    pets: Count | None = None

    @model_serializer(mode='wrap')
    def serialize_fields(self, handler):
        data = handler(self)
        return {key: value for key, value in data.items() if key in self.model_fields_set}

    @model_validator(mode='after')
    def false_trip_fields(self):
        if self.hasTrip is False and self.model_fields_set != {'hasTrip'}:
            raise ValueError('A trip marked false cannot include other fields')
        return self

    @field_validator('description')
    @classmethod
    def description_length(cls, value):
        return checked_text(value, 2000, empty=True)

    @field_validator('startDate', 'endDate')
    @classmethod
    def calendar_date(cls, value):
        if value and date.fromisoformat(value).isoformat() != value:
            raise ValueError('Expected YYYY-MM-DD')
        return value

    @field_validator('flexibleMonths')
    @classmethod
    def months(cls, value):
        if value is not None:
            if len(set(value)) != len(value) or any(date.fromisoformat(month + '-01').strftime('%Y-%m') != month for month in value):
                raise ValueError('Expected unique YYYY-MM months')
        return value

    @field_validator('destinations')
    @classmethod
    def locations(cls, value):
        if value is not None and (any(not item.strip() or '\x00' in item for item in value)
                                  or len({item.strip().casefold() for item in value}) != len(value)):
            raise ValueError('Expected unique nonblank destinations')
        return value


class NextTrip(NextTripFields):
    @model_validator(mode='after')
    def validate_trip(self):
        if self.hasTrip is True and not (self.destination.strip() or self.destinations or self.description.strip()):
            raise ValueError('A planned trip needs a destination or description')
        if self.destinations is not None and 'destination' in self.model_fields_set and self.destination != ', '.join(self.destinations):
            raise ValueError('Destination and destinations disagree')
        if self.startDate and self.endDate and self.startDate > self.endDate:
            raise ValueError('End date precedes start date')
        if self.dateMode == 'flexible' and (self.startDate or self.endDate):
            raise ValueError('Flexible dates cannot include fixed dates')
        if self.dateMode == 'dates' and bool(self.startDate) != bool(self.endDate):
            raise ValueError('Fixed dates require both dates')
        return self


def object_value(value):
    return value if isinstance(value, dict) else {}


def overlay_active(preferences, path):
    overlay = PATHS[path].overlay
    return bool(overlay) and isinstance(object_value(preferences.get('personalizationMemories')).get(overlay), list)


def validate_value(path, value):
    spec = PATHS[path]
    if path == 'nextTrip':
        return NextTrip.model_validate(value).model_dump(exclude_unset=True)
    if spec.other and isinstance(value, dict):
        return OtherValue.model_validate(value).model_dump()
    if spec.choices:
        if not isinstance(value, str) or value not in spec.choices or value == 'Other':
            raise ValueError('Expected a supported choice or Other with text')
        return value
    return checked_text(value, spec.text_limit)


def values_at(preferences, path):
    """Return valid rows and whether legacy data requires review for this path."""
    spec = PATHS[path]
    if path == 'nextTrip':
        if path not in preferences:
            return [], False
        try:
            return [validate_value(path, preferences[path])], False
        except ValueError:
            return [], True
    group, field = path.split('.')
    raw = preferences.get(group, {})
    if not isinstance(raw, dict):
        return [], True
    value = raw.get(field, [] if spec.multiple else '')
    if spec.multiple and not isinstance(value, list):
        return [], True
    values = value if spec.multiple else ([] if value == '' else [value])
    rows = []
    review = bool(spec.other and raw.get(spec.other) and 'Other' not in values)
    for item in values:
        try:
            if item == 'Other' and spec.other:
                item = {'option': 'Other', 'text': raw.get(spec.other, '')}
            validated = validate_value(path, item)
            if validated in rows:
                review = True
            else:
                rows.append(validated)
        except ValueError:
            review = True
    return rows, review


def project(preferences, *, group=None, retrieval=False):
    """Use raw stored keys without reviving a hidden legacy overlay or leaking unrelated fields."""
    preferences = object_value(preferences)
    for path in PATHS:
        if group and path.split('.')[0] != group:
            continue
        hidden = overlay_active(preferences, path)
        values, review = values_at(preferences, path)
        if retrieval and (hidden or review or path in {'nextTrip', 'wrappingUp.notes'}):
            continue
        yield path, values if not hidden else [], review or hidden


class AddPreference(StrictModel):
    action: Literal['add']
    path: Path
    value: str | OtherValue | NextTrip

    @model_validator(mode='after')
    def check_value(self):
        validate_value(self.path, self.value.model_dump(exclude_unset=True) if isinstance(self.value, BaseModel) else self.value)
        if self.path == 'nextTrip' and (not isinstance(self.value, NextTrip) or self.value.hasTrip is None):
            raise ValueError('Choose whether a planned trip exists')
        return self


class PreferenceSelector(StrictModel):
    path: Path
    item_id: str = Field(min_length=1, max_length=64)
    expected_revision: str = Field(min_length=1, max_length=64)


class UpdatePreference(PreferenceSelector):
    action: Literal['update']
    value: str | OtherValue | NextTripFields

    @model_validator(mode='after')
    def check_value(self):
        if self.path == 'nextTrip':
            if not isinstance(self.value, NextTripFields) or not self.value.model_fields_set:
                raise ValueError('Expected a nextTrip patch')
        else:
            validate_value(self.path, self.value.model_dump() if isinstance(self.value, BaseModel) else self.value)
        return self


class DeletePreference(PreferenceSelector):
    action: Literal['delete']
    remove_fields: list[Literal['description', 'destination', 'destinations', 'dateMode', 'startDate', 'endDate',
                                'flexibleDays', 'flexibleMonths', 'adults', 'children', 'infants', 'pets']] = Field(default_factory=list)

    @model_validator(mode='after')
    def check_fields(self):
        if self.remove_fields and self.path != 'nextTrip':
            raise ValueError('Only nextTrip supports deleting fields')
        if len(set(self.remove_fields)) != len(self.remove_fields):
            raise ValueError('Duplicate fields')
        return self


Mutation = Annotated[AddPreference | UpdatePreference | DeletePreference, Field(discriminator='action')]
