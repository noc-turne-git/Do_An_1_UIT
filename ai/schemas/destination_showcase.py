"""Sourced destination advice. Model prose and catalog facts have separate fields."""
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import Field, StrictInt, model_validator
from shared.contracts import Model

Text = Annotated[str, Field(min_length=1, max_length=1600)]
Key = Annotated[str, Field(min_length=1, max_length=256)]


class PlaceHighlight(Model):
    place_id: Key
    experience: Text


class EventHighlight(Model):
    source_id: Key
    name: Text
    start_date: date
    end_date: date
    location: Text
    experience: Text
    evidence: Annotated[str, Field(min_length=1, max_length=1000)]
    image_index: StrictInt | None = Field(default=None, ge=0, le=4)

    @model_validator(mode='after')
    def ordered_dates(self):
        if self.end_date < self.start_date:
            raise ValueError('Event end_date precedes start_date')
        return self


class DestinationAdvice(Model):
    area_id: Key
    headline: Text
    description: Text
    why_it_fits: Text
    highlights: list[PlaceHighlight] = Field(max_length=3)
    events: list[EventHighlight] = Field(max_length=2)
    considerations: Text


class ComparisonValue(Model):
    area_id: Key
    text: Text


class ComparisonRow(Model):
    criterion: Text
    values: list[ComparisonValue] = Field(min_length=1, max_length=4)


class DestinationShowcaseOutput(Model):
    introduction: Text
    destinations: list[DestinationAdvice] = Field(min_length=1, max_length=4)
    comparison: list[ComparisonRow] = Field(max_length=4)
    recommendation: Text
    follow_up_question: Text


class ShowcasePlace(Model):
    place_id: Key
    name: str
    area_id: str
    description: str | None = None
    category: str | None = None
    address: str | None = None
    rating: float | None = None
    price: dict | None = None
    photos: list[dict] = Field(default_factory=list, max_length=1)

    def model_facts(self):
        return {**self.model_dump(exclude={'photos', 'description'}),
                'description': self.description[:800] if self.description else None, 'has_photo': bool(self.photos)}


class EventSource(Model):
    source_id: Key
    area_id: str
    title: str
    url: str
    excerpt: str
    published_date: str | None = None
    retrieved_at: datetime
    images: list[dict] = Field(default_factory=list, max_length=5)

    def model_facts(self):
        return self.model_dump(mode='json', exclude={'images', 'excerpt'}) | {
            'excerpt': self.excerpt[:2500],
            'images': [{'index': i, 'description': image.get('description', '')}
                       for i, image in enumerate(self.images)]}


class DestinationShowcase(Model):
    question_id: str
    episode_id: str
    generated_at: datetime
    window_start: date
    window_end: date
    window_kind: Literal['trip', 'requested', 'reference']
    cities: dict[str, str]
    content: DestinationShowcaseOutput
    places: list[ShowcasePlace]
    sources: list[EventSource]
    warnings: list[str] = Field(default_factory=list)

    def reference_context(self):
        """Images and raw source payloads never enter the next model context."""
        return dict(question_id=self.question_id, cities=self.cities, content=self.content.model_dump(mode='json'),
                    places=[dict(place_id=p.place_id, name=p.name, area_id=p.area_id, address=p.address)
                            for p in self.places], window_kind=self.window_kind,
                    window_start=str(self.window_start), window_end=str(self.window_end))
