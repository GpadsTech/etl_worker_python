"""Modelo comum externo: não depende de Firebase nem de unidade/fuso implícitos."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math

from app.connectors.contracts import InvalidRecord, json_value, text


def utc_text(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InvalidRecord("timestamp_without_timezone")
    try:
        return value.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        raise InvalidRecord("invalid_timestamp") from None


def finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def stable_key(kind, values):
    json_value(values)
    encoded = json.dumps([kind, values], sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False)
    return kind + ":" + hashlib.sha256(encoded.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ObservationPoint:
    kind: str
    original_id: str
    name: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    grid_id: str | None = None
    cell_id: str | None = None

    def __post_init__(self):
        text(self.original_id, "point_original_id")
        if self.name is not None:
            text(self.name, "point_name")
        if self.kind not in ("station", "grid_cell"):
            raise InvalidRecord("invalid_point_kind")
        if self.kind == "grid_cell":
            text(self.grid_id, "grid_id")
            text(self.cell_id, "cell_id")
        elif self.grid_id is not None or self.cell_id is not None:
            raise InvalidRecord("station_cannot_be_grid_cell")
        if (self.latitude is None) != (self.longitude is None):
            raise InvalidRecord("incomplete_coordinates")
        for value, bound in ((self.latitude, 90), (self.longitude, 180)):
            if value is not None and (not finite_number(value) or not -bound <= value <= bound):
                raise InvalidRecord("invalid_coordinates")

    @property
    def point_key(self):
        # Coordenadas/nome podem ser corrigidos sem trocar a identidade.
        return stable_key("point-v1", [self.kind, self.original_id, self.grid_id, self.cell_id])


@dataclass(frozen=True, slots=True)
class ExternalObservation:
    observation_key: str
    point: ObservationPoint
    variable: str
    unit: str
    observed_start: datetime
    observed_end: datetime
    time_reference: str
    reference_time: datetime
    value: float
    original_id: str | None = None
    quality: dict = field(default_factory=lambda: {"status": "unknown"})

    def __post_init__(self):
        for name in ("observation_key", "variable", "unit"):
            text(getattr(self, name), name)
        if len(self.observation_key.encode()) > 512:
            raise InvalidRecord("observation_key_too_long")
        if not isinstance(self.point, ObservationPoint):
            raise InvalidRecord("invalid_point")
        if self.original_id is not None:
            text(self.original_id, "original_id")
        for value in (self.observed_start, self.observed_end, self.reference_time):
            utc_text(value)
        if self.observed_end < self.observed_start:
            raise InvalidRecord("inverted_observed_interval")
        if self.time_reference == "instant":
            if not self.observed_start == self.observed_end == self.reference_time:
                raise InvalidRecord("invalid_instant_reference")
        elif self.time_reference == "interval_end":
            if self.observed_start >= self.observed_end or self.reference_time != self.observed_end:
                raise InvalidRecord("invalid_interval_reference")
        elif self.time_reference != "issue_time":
            raise InvalidRecord("invalid_time_reference")
        if not finite_number(self.value):
            raise InvalidRecord("invalid_value")
        if not isinstance(self.quality, dict):
            raise InvalidRecord("invalid_quality")
        json_value(self.quality)


def observation_key(record_identity, point, variable, start, end, time_reference, reference_time,
                    dimensions=None):
    """Versão de algoritmo estável; valor/unidade/qualidade/versão do conector não entram."""
    return stable_key("obs-v1", [
        text(record_identity, "record_identity"), point.point_key, text(variable, "variable"),
        utc_text(start), utc_text(end), time_reference, utc_text(reference_time),
        dimensions if dimensions is not None else {},
    ])
