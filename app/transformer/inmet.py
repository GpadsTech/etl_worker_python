"""Temperatura horária: unidade e UTC declarados no cabeçalho oficial."""

from datetime import datetime, timezone
import math
import re

from app.connectors.contracts import InvalidRecord
from app.connectors.inmet import TEMPERATURE
from app.connectors.observations import ExternalObservation, ObservationPoint, observation_key


def normalize_inmet(record):
    payload = record.payload
    if payload["source_header"] != TEMPERATURE or payload["unit"] != "degC":
        raise InvalidRecord("unknown_inmet_unit")
    reading = payload["reading"]
    if reading is None:
        raise InvalidRecord("malformed_inmet_row")
    if reading == "":
        raise InvalidRecord("missing_inmet_reading")
    if not re.fullmatch(r"-?(?:[0-9]+(?:,[0-9]*)?|,[0-9]+)", reading):
        raise InvalidRecord("malformed_inmet_reading")
    value = float(reading.replace(",", "."))
    if not math.isfinite(value) or value < -273.15:
        raise InvalidRecord("malformed_inmet_reading")
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3])00 UTC", payload["hour"]):
        raise InvalidRecord("malformed_inmet_hour")
    try:
        instant = datetime.strptime(payload["date"] + " " + payload["hour"],
                                    "%Y/%m/%d %H%M UTC").replace(tzinfo=timezone.utc)
        meta = payload["station"]
        point = ObservationPoint(
            "station", meta["CODIGO (WMO):"], meta["ESTACAO:"],
            float(meta["LATITUDE:"].replace(",", ".")),
            float(meta["LONGITUDE:"].replace(",", ".")),
        )
    except (ValueError, KeyError):
        raise InvalidRecord("malformed_inmet_metadata") from None
    yield ExternalObservation(
        observation_key(record.record_key, point, "air_temperature",
                        instant, instant, "instant", instant),
        point, "air_temperature", "degC", instant, instant, "instant", instant,
        value, original_id=record.original_id,
        quality={"status": "unknown", "source_quality_flag": "not_provided"},
    )
