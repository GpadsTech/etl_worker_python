-- Estrutura externa independente do histórico Firebase. Aplicar como dono.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS etl_private.external_sources (
    source_key TEXT PRIMARY KEY CHECK (source_key ~ '^[a-z][a-z0-9_.:-]{0,127}$'),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    metadata JSONB NOT NULL CHECK (jsonb_typeof(metadata) = 'object'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS etl_private.external_points (
    source_key TEXT NOT NULL REFERENCES etl_private.external_sources,
    point_key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('station', 'grid_cell')),
    original_id TEXT NOT NULL CHECK (length(trim(original_id)) > 0),
    name TEXT,
    latitude DOUBLE PRECISION CHECK (latitude BETWEEN -90 AND 90),
    longitude DOUBLE PRECISION CHECK (longitude BETWEEN -180 AND 180),
    grid_id TEXT,
    cell_id TEXT,
    PRIMARY KEY (source_key, point_key),
    CHECK ((latitude IS NULL) = (longitude IS NULL)),
    CHECK (
        (kind = 'station' AND grid_id IS NULL AND cell_id IS NULL)
        OR (kind = 'grid_cell' AND length(trim(grid_id)) > 0
            AND length(trim(cell_id)) > 0 AND grid_id IS NOT NULL AND cell_id IS NOT NULL)
    )
);

CREATE TABLE IF NOT EXISTS etl_private.external_runs (
    run_id UUID PRIMARY KEY,
    source_key TEXT NOT NULL REFERENCES etl_private.external_sources,
    stream_key TEXT NOT NULL CHECK (length(trim(stream_key)) > 0 AND octet_length(stream_key) <= 512),
    connector_version TEXT NOT NULL CHECK (length(trim(connector_version)) > 0),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    records_seen INTEGER NOT NULL DEFAULT 0 CHECK (records_seen >= 0),
    inserted INTEGER NOT NULL DEFAULT 0 CHECK (inserted >= 0),
    existing INTEGER NOT NULL DEFAULT 0 CHECK (existing >= 0),
    rejected INTEGER NOT NULL DEFAULT 0 CHECK (rejected >= 0),
    pages_committed INTEGER NOT NULL DEFAULT 0 CHECK (pages_committed >= 0),
    error_type TEXT,
    UNIQUE (source_key, stream_key, run_id),
    CHECK ((status = 'running') = (finished_at IS NULL))
);

CREATE TABLE IF NOT EXISTS etl_private.external_observations (
    source_key TEXT NOT NULL,
    observation_key TEXT NOT NULL CHECK (length(observation_key) > 0 AND octet_length(observation_key) <= 512),
    record_key TEXT NOT NULL CHECK (length(trim(record_key)) > 0 AND octet_length(record_key) <= 512),
    original_id TEXT,
    point_key TEXT NOT NULL,
    variable TEXT NOT NULL CHECK (length(trim(variable)) > 0),
    unit TEXT NOT NULL CHECK (length(trim(unit)) > 0),
    observed_start TIMESTAMPTZ NOT NULL,
    observed_end TIMESTAMPTZ NOT NULL,
    time_reference TEXT NOT NULL CHECK (time_reference IN ('instant', 'interval_end', 'issue_time')),
    reference_time TIMESTAMPTZ NOT NULL,
    value DOUBLE PRECISION NOT NULL CHECK (
        value NOT IN ('NaN'::DOUBLE PRECISION, 'Infinity'::DOUBLE PRECISION, '-Infinity'::DOUBLE PRECISION)
    ),
    quality JSONB NOT NULL CHECK (jsonb_typeof(quality) = 'object'),
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    connector_version TEXT NOT NULL CHECK (length(trim(connector_version)) > 0),
    stream_key TEXT NOT NULL,
    run_id UUID NOT NULL,
    raw_payload JSONB NOT NULL,
    PRIMARY KEY (source_key, observation_key),
    FOREIGN KEY (source_key, point_key) REFERENCES etl_private.external_points,
    FOREIGN KEY (source_key, stream_key, run_id) REFERENCES etl_private.external_runs (source_key, stream_key, run_id),
    CHECK (observed_end >= observed_start),
    CHECK (
        (time_reference = 'instant' AND observed_start = observed_end AND reference_time = observed_start)
        OR (time_reference = 'interval_end' AND observed_end > observed_start AND reference_time = observed_end)
        OR time_reference = 'issue_time'
    )
);
CREATE INDEX IF NOT EXISTS idx_external_point_time
ON etl_private.external_observations (source_key, point_key, observed_start DESC);

CREATE TABLE IF NOT EXISTS etl_private.external_checkpoints (
    source_key TEXT NOT NULL,
    stream_key TEXT NOT NULL,
    cursor JSONB NOT NULL CHECK (jsonb_typeof(cursor) = 'object'),
    run_id UUID NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_key, stream_key),
    FOREIGN KEY (source_key, stream_key, run_id) REFERENCES etl_private.external_runs (source_key, stream_key, run_id)
);

CREATE TABLE IF NOT EXISTS etl_private.external_rejections (
    source_key TEXT NOT NULL,
    stream_key TEXT NOT NULL,
    record_key TEXT NOT NULL CHECK (length(trim(record_key)) > 0 AND octet_length(record_key) <= 512),
    original_id TEXT,
    payload JSONB NOT NULL,
    reason_code TEXT NOT NULL,
    connector_version TEXT NOT NULL,
    run_id UUID NOT NULL,
    rejected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_key, stream_key, record_key),
    FOREIGN KEY (source_key, stream_key, run_id) REFERENCES etl_private.external_runs (source_key, stream_key, run_id)
);

-- Access policy: nenhuma exposição automática de conteúdo bruto à IA/Data API.
DO $$
DECLARE
    table_name TEXT;
    api_role TEXT;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'external_sources', 'external_points', 'external_runs',
        'external_observations', 'external_checkpoints', 'external_rejections'
    ] LOOP
        EXECUTE format('REVOKE ALL ON etl_private.%I FROM PUBLIC, etl_writer, ai_reader', table_name);
        FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
                EXECUTE format('REVOKE ALL ON etl_private.%I FROM %I', table_name, api_role);
            END IF;
        END LOOP;
    END LOOP;
END $$;
GRANT SELECT, INSERT ON etl_private.external_sources, etl_private.external_points,
    etl_private.external_observations, etl_private.external_rejections TO etl_writer;
GRANT SELECT, INSERT, UPDATE ON etl_private.external_runs, etl_private.external_checkpoints TO etl_writer;
COMMIT;
