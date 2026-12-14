"""NASA POWER diário: um dia UTC vira um intervalo [00:00, 00:00 do dia seguinte).

Valor faltante (fill_value, -999 na ETL-M1) é rejeitado, nunca vira zero.
Chuva 0.0 é medição válida: a ausência é reconhecida só pelo fill_value.
"""

from datetime import datetime, timedelta, timezone
import math

from app.connectors.contracts import InvalidRecord
from app.connectors.nasa_power import PARAMETERS
from app.connectors.observations import ExternalObservation, ObservationPoint, observation_key


# Unidade declarada pela API -> unidade gravada no projeto (mesma grandeza, sem conversão).
UNITS = {"C": "degC", "mm/day": "mm/day"}
# Grade da NASA ainda sem resolução confirmada: célula provisória pela coordenada da resposta.
GRID_ID = "nasa-power-daily-point-provisional"


def normalize_nasa_power(record):
    payload = record.payload
    name = payload["parameter"]
    if name not in PARAMETERS or payload["units"] != PARAMETERS[name][1]:
        raise InvalidRecord("unknown_nasa_power_unit")
    variable = PARAMETERS[name][0]

    value = payload["value"]
    # bool é subclasse de int em Python: recusar antes da comparação numérica.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidRecord("malformed_nasa_power_value")
    if value == payload["fill_value"]:
        raise InvalidRecord("missing_nasa_power_value")
    if not math.isfinite(value):
        raise InvalidRecord("malformed_nasa_power_value")
    if variable == "air_temperature_2m_daily_mean" and value < -273.15:
        raise InvalidRecord("malformed_nasa_power_value")
    if variable == "precipitation_corrected" and value < 0:
        raise InvalidRecord("negative_nasa_power_precipitation")

    try:
        start = datetime.strptime(payload["date"], "%Y%m%d").replace(tzinfo=timezone.utc)
        point_data = payload["point"]
        cell = f"{point_data['latitude']:.3f},{point_data['longitude']:.3f}"
        point = ObservationPoint(
            "grid_cell", cell, None, point_data["latitude"], point_data["longitude"],
            grid_id=GRID_ID, cell_id=cell,
        )
    except (ValueError, KeyError, TypeError):
        raise InvalidRecord("malformed_nasa_power_metadata") from None
    end = start + timedelta(days=1)

    yield ExternalObservation(
        observation_key(record.record_key, point, variable, start, end, "interval_end", end),
        point, variable, UNITS[payload["units"]], start, end, "interval_end", end,
        float(value), original_id=record.original_id,
        quality={
            "status": "unknown", "source_quality_flag": "not_provided",
            "data_kind": "model_reanalysis",
            "sources": payload["provenance"].get("sources"),
        },
    )
