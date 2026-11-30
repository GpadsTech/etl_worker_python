"""Transformação do exemplo externo; datas sem fuso/unidades ausentes são rejeitadas."""

from datetime import datetime
import math

from app.connectors.contracts import InvalidRecord, text
from app.connectors.observations import ExternalObservation, ObservationPoint, observation_key


def timestamp(payload, field):
    value = payload.get(field)
    if not isinstance(value, str):
        raise InvalidRecord("invalid_" + field)
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        raise InvalidRecord("invalid_" + field) from None
    if result.tzinfo is None or result.utcoffset() is None:
        raise InvalidRecord("timestamp_without_timezone")
    return result


def normalize_external(record):
    payload = record.payload
    if not isinstance(payload, dict):
        raise InvalidRecord("payload_not_object")
    location = payload.get("point")
    if not isinstance(location, dict):
        raise InvalidRecord("missing_point")
    point = ObservationPoint(
        kind=location.get("kind"), original_id=location.get("original_id"),
        name=location.get("name"), latitude=location.get("latitude"),
        longitude=location.get("longitude"), grid_id=location.get("grid_id"),
        cell_id=location.get("cell_id"),
    )
    variable = text(payload.get("variable"), "variable")
    unit = text(payload.get("unit"), "unit")
    start, end = timestamp(payload, "observed_start"), timestamp(payload, "observed_end")
    reference = timestamp(payload, "reference_time")
    value = payload.get("value")
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise InvalidRecord("invalid_value")
    try:
        value = float(value)
    except (ValueError, OverflowError):
        raise InvalidRecord("invalid_value") from None
    if not math.isfinite(value):
        raise InvalidRecord("invalid_value")
    quality = payload.get("quality")
    if quality is None:
        quality = {"status": "unknown"}
    elif not isinstance(quality, dict):
        quality = {"source_code": quality}
    time_reference = payload.get("time_reference")
    yield ExternalObservation(
        observation_key=observation_key(
            record.record_key, point, variable, start, end, time_reference, reference,
            payload.get("dimensions", {}),
        ),
        point=point, variable=variable, unit=unit, observed_start=start, observed_end=end,
        time_reference=time_reference, reference_time=reference, value=value,
        original_id=record.original_id, quality=quality,
    )
