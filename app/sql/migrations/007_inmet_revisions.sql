-- Atualização histórica explícita de publicação INMET, com auditoria atômica.
-- A primeira carga usa 006. Só a aplicação de revisões exige esta tabela.
BEGIN;
SET LOCAL lock_timeout = '5s';
CREATE TABLE IF NOT EXISTS etl_private.external_observation_revisions (
    revision_id UUID PRIMARY KEY,
    source_key TEXT NOT NULL,
    observation_key TEXT NOT NULL,
    stream_key TEXT NOT NULL,
    run_id UUID NOT NULL,
    old_artifact_sha256 TEXT NOT NULL CHECK (old_artifact_sha256 ~ '^[0-9a-f]{64}$'),
    new_artifact_sha256 TEXT NOT NULL CHECK (new_artifact_sha256 ~ '^[0-9a-f]{64}$'),
    before_row JSONB NOT NULL,
    after_row JSONB NOT NULL,
    reason TEXT NOT NULL DEFAULT 'inmet_republished_archive',
    revised_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor TEXT NOT NULL DEFAULT session_user,
    FOREIGN KEY (source_key, observation_key)
        REFERENCES etl_private.external_observations (source_key, observation_key),
    FOREIGN KEY (source_key, stream_key, run_id)
        REFERENCES etl_private.external_runs (source_key, stream_key, run_id),
    CHECK (old_artifact_sha256 <> new_artifact_sha256)
);
REVOKE ALL ON etl_private.external_observation_revisions FROM PUBLIC, etl_writer, ai_reader;
DO $$
DECLARE api_role TEXT;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON etl_private.external_observation_revisions FROM %I', api_role);
        END IF;
    END LOOP;
END $$;
COMMIT;
