-- Run as the migration owner. Runtime connections always assume nllint_runtime.
SET LOCAL search_path=public,pg_catalog;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nllint_runtime') THEN
        CREATE ROLE nllint_runtime NOLOGIN NOBYPASSRLS;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION nllint_user_id() RETURNS bigint
LANGUAGE sql STABLE
AS $$ SELECT nullif(current_setting('nllint.user_id', true), '')::bigint $$;

CREATE TABLE IF NOT EXISTS users (
    id bigint PRIMARY KEY CHECK (id >= 0)
);
CREATE TABLE IF NOT EXISTS projects (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    parent_id bigint,
    routing bytea,
    UNIQUE (user_id, id),
    UNIQUE (user_id, name),
    FOREIGN KEY (user_id, parent_id) REFERENCES projects(user_id,id),
    CHECK (parent_id IS DISTINCT FROM id)
);
CREATE TABLE IF NOT EXISTS api_keys (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    digest text NOT NULL UNIQUE,
    prefix text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    UNIQUE (user_id,id)
);
CREATE TABLE IF NOT EXISTS streams (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    key_id bigint NOT NULL,
    project_id bigint NOT NULL,
    cursor bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id,key_id,project_id),
    FOREIGN KEY (user_id,key_id) REFERENCES api_keys(user_id,id),
    FOREIGN KEY (user_id,project_id) REFERENCES projects(user_id,id)
);
CREATE TABLE IF NOT EXISTS texts (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    key_id bigint NOT NULL,
    hash text NOT NULL,
    body text NOT NULL,
    PRIMARY KEY (user_id,key_id,hash),
    FOREIGN KEY (user_id,key_id) REFERENCES api_keys(user_id,id)
);
CREATE TABLE IF NOT EXISTS file_rules (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    key_id bigint NOT NULL,
    project_id bigint NOT NULL,
    file_path text NOT NULL,
    rule_path text NOT NULL,
    file_hash text NOT NULL,
    rule_hash text NOT NULL,
    prompt_hash text NOT NULL,
    file_label boolean,
    labeler_identity jsonb,
    file_labeled_at timestamptz,
    force_requested boolean NOT NULL DEFAULT false,
    revision bigint NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id,key_id,project_id) REFERENCES streams(user_id,key_id,project_id),
    FOREIGN KEY (user_id,key_id,file_hash) REFERENCES texts(user_id,key_id,hash),
    FOREIGN KEY (user_id,key_id,rule_hash) REFERENCES texts(user_id,key_id,hash),
    FOREIGN KEY (user_id,key_id,prompt_hash) REFERENCES texts(user_id,key_id,hash),
    UNIQUE (user_id,id),
    UNIQUE (key_id, project_id, file_path, rule_path, file_hash, rule_hash, prompt_hash)
);
CREATE INDEX IF NOT EXISTS file_rules_changes ON file_rules (key_id, project_id, revision) WHERE revision > 0;
CREATE INDEX IF NOT EXISTS file_rules_rule_history ON file_rules (project_id, rule_path, id DESC);
CREATE TABLE IF NOT EXISTS traces (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id text PRIMARY KEY,
    key_id bigint NOT NULL,
    project_id bigint NOT NULL,
    file_path text NOT NULL,
    version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id,id),
    FOREIGN KEY (user_id,key_id,project_id) REFERENCES streams(user_id,key_id,project_id)
);
CREATE INDEX IF NOT EXISTS traces_recent ON traces (created_at DESC, id);
CREATE INDEX IF NOT EXISTS traces_filter ON traces (key_id, project_id, created_at DESC);
CREATE TABLE IF NOT EXISTS provider_versions (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id bigint NOT NULL,
    version text NOT NULL,
    routing bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id,id),
    UNIQUE (project_id,version),
    FOREIGN KEY (user_id,project_id) REFERENCES projects(user_id,id)
);
CREATE TABLE IF NOT EXISTS runs (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    pair_id bigint NOT NULL,
    version text NOT NULL,
    batch_id text NOT NULL,
    cache_identity text NOT NULL,
    stage text NOT NULL DEFAULT 'file' CHECK (stage IN ('file','ranges','adjudication','ready','failed')),
    attempts integer NOT NULL DEFAULT 0,
    available_at timestamptz NOT NULL DEFAULT now(),
    error text,
    provider_version_id bigint NOT NULL,
    UNIQUE (user_id,id),
    UNIQUE (pair_id, version),
    FOREIGN KEY (user_id,pair_id) REFERENCES file_rules(user_id,id),
    FOREIGN KEY (user_id,batch_id) REFERENCES traces(user_id,id),
    FOREIGN KEY (user_id,provider_version_id) REFERENCES provider_versions(user_id,id)
);
ALTER TABLE runs ADD COLUMN IF NOT EXISTS last_recovery_at timestamptz;
CREATE INDEX IF NOT EXISTS runs_by_content ON runs (cache_identity,id);
CREATE INDEX IF NOT EXISTS runs_queue ON runs (user_id, available_at, id)
    WHERE stage IN ('file','ranges','adjudication');
CREATE TABLE IF NOT EXISTS trace_runs (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    trace_id text NOT NULL,
    run_id bigint NOT NULL,
    rule_id text NOT NULL,
    PRIMARY KEY (trace_id, run_id),
    UNIQUE (trace_id, rule_id),
    FOREIGN KEY (user_id,trace_id) REFERENCES traces(user_id,id),
    FOREIGN KEY (user_id,run_id) REFERENCES runs(user_id,id)
);
CREATE INDEX IF NOT EXISTS trace_runs_by_run ON trace_runs (run_id);
-- One row per outbound attempt. The result is appended in a separate transaction.
CREATE TABLE IF NOT EXISTS provider_requests (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider_version_id bigint NOT NULL,
    trace_id text NOT NULL,
    stage text NOT NULL CHECK (stage IN ('file','ranges','adjudication')),
    run_ids bigint[] NOT NULL CHECK (cardinality(run_ids) > 0),
    question_count integer CHECK (question_count > 0),
    request_options jsonb NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (user_id,id),
    FOREIGN KEY (user_id,provider_version_id) REFERENCES provider_versions(user_id,id),
    FOREIGN KEY (user_id,trace_id) REFERENCES traces(user_id,id)
);
CREATE INDEX IF NOT EXISTS provider_requests_runs ON provider_requests USING gin (run_ids);
CREATE INDEX IF NOT EXISTS provider_requests_recent ON provider_requests (user_id,started_at);
CREATE TABLE IF NOT EXISTS provider_request_results (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    request_id bigint PRIMARY KEY,
    finished_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    http_status integer CHECK (http_status BETWEEN 100 AND 599),
    transport_error text,
    upstream_request_id text,
    resolved_model text,
    resolved_service_tier text,
    usage jsonb,
    CHECK ((http_status IS NULL) <> (transport_error IS NULL)),
    FOREIGN KEY (user_id,request_id) REFERENCES provider_requests(user_id,id)
);

CREATE TABLE IF NOT EXISTS questions (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    run_id bigint NOT NULL,
    stage text NOT NULL CHECK (stage IN ('file','ranges','adjudication')),
    start_line integer NOT NULL DEFAULT 0,
    end_line integer NOT NULL DEFAULT 0,
    decision boolean,
    confidence double precision CHECK (confidence BETWEEN 0 AND 1),
    model text NOT NULL,
    provider_request_id bigint,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, stage, start_line, end_line),
    FOREIGN KEY (user_id,run_id) REFERENCES runs(user_id,id),
    CONSTRAINT questions_provider_request_fk
        FOREIGN KEY (user_id,provider_request_id) REFERENCES provider_requests(user_id,id),
    CHECK (
        (stage = 'adjudication' AND start_line >= 1 AND end_line >= start_line)
        OR (stage <> 'adjudication' AND start_line = 0 AND end_line = 0)
    )
);

CREATE TABLE IF NOT EXISTS range_candidates (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    run_id bigint NOT NULL,
    start_line integer NOT NULL CHECK (start_line >= 1),
    end_line integer NOT NULL CHECK (end_line >= start_line),
    PRIMARY KEY (run_id, start_line, end_line),
    FOREIGN KEY (user_id,run_id) REFERENCES runs(user_id,id)
);
CREATE TABLE IF NOT EXISTS range_annotations (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    pair_id bigint NOT NULL,
    start_line integer NOT NULL CHECK (start_line >= 1),
    end_line integer NOT NULL CHECK (end_line >= start_line),
    decision boolean NOT NULL,
    labeler_identity jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (pair_id, start_line, end_line),
    FOREIGN KEY (user_id,pair_id) REFERENCES file_rules(user_id,id)
);

CREATE TABLE IF NOT EXISTS agentic_labelers (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    model text NOT NULL,
    max_tool_calls integer NOT NULL CHECK (max_tool_calls BETWEEN 0 AND 12),
    instructions text NOT NULL DEFAULT '',
    configured_via text,
    reasoning_effort text CHECK (reasoning_effort IN ('none','minimal','low','medium','high','xhigh')),
    built_in boolean NOT NULL DEFAULT false,
    deleted_at timestamptz,
    UNIQUE (user_id,id)
);

ALTER TABLE agentic_labelers ADD COLUMN IF NOT EXISTS triggers jsonb NOT NULL DEFAULT '[]';

-- Convert saved per-kind settings once, preserving tenant isolation and inactive triggers.
DO $$
DECLARE owner_id bigint;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema='public' AND table_name='agentic_labelers' AND column_name='triggers'
                     AND column_default='''{}''::jsonb') THEN
        RETURN;
    END IF;
    FOR owner_id IN SELECT id FROM users LOOP
        PERFORM set_config('nllint.user_id', owner_id::text, true);
        UPDATE agentic_labelers l SET triggers=coalesce((
            SELECT jsonb_agg((entry - 'enabled') || jsonb_build_object('kind',kind))
            FROM jsonb_each(l.triggers) AS kinds(kind,settings)
            CROSS JOIN LATERAL jsonb_array_elements(CASE jsonb_typeof(settings)
                WHEN 'array' THEN settings
                ELSE jsonb_build_array(settings) END) AS entries(entry)
            WHERE entry->'enabled' = 'true'::jsonb
               OR (jsonb_typeof(settings)='array' AND NOT entry ? 'enabled')
        ), '[]'::jsonb)
        WHERE user_id=owner_id AND jsonb_typeof(l.triggers)='object';
    END LOOP;
    PERFORM set_config('nllint.user_id', '', true);
END $$;
ALTER TABLE agentic_labelers ALTER COLUMN triggers SET DEFAULT '[]';
ALTER TABLE agentic_labelers DROP COLUMN IF EXISTS trigger_rank;

CREATE TABLE IF NOT EXISTS agentic_labels (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    run_id bigint NOT NULL,
    labeler_id bigint NOT NULL,
    ranges jsonb NOT NULL,
    labeler_identity jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id,labeler_id),
    FOREIGN KEY (user_id,run_id) REFERENCES runs(user_id,id),
    FOREIGN KEY (user_id,labeler_id) REFERENCES agentic_labelers(user_id,id)
);
CREATE INDEX IF NOT EXISTS agentic_labels_by_labeler ON agentic_labels (user_id,labeler_id);

-- Keep a built-in labeler separate from a custom labeler with the same name.
CREATE UNIQUE INDEX IF NOT EXISTS agentic_labelers_active_user_name_kind
    ON agentic_labelers (user_id,name,built_in) WHERE deleted_at IS NULL;

CREATE OR REPLACE FUNCTION nllint_seed_default_labeler(owner_id bigint) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog
AS $$
DECLARE
    previous_user_id text := current_setting('nllint.user_id', true);
BEGIN
    PERFORM set_config('nllint.user_id', owner_id::text, true);
    INSERT INTO public.agentic_labelers
        (user_id,name,model,max_tool_calls,instructions,configured_via,reasoning_effort,built_in)
    SELECT owner_id,'gpt-sol-6.2-low','openai/gpt-6.2-sol',4,
        'Thoroughly adjudicate this potential code smell. Use as few lookups as possible but be sure to understand the context!',
        'builtin','low',true
    WHERE NOT EXISTS (
        SELECT 1 FROM public.agentic_labelers
        WHERE user_id=owner_id AND name='gpt-sol-6.2-low' AND built_in
    )
    ON CONFLICT (user_id,name,built_in) WHERE deleted_at IS NULL DO NOTHING;
    PERFORM set_config('nllint.user_id', coalesce(previous_user_id, ''), true);
END $$;

CREATE OR REPLACE FUNCTION nllint_seed_user_labeler() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog
AS $$
BEGIN
    PERFORM public.nllint_seed_default_labeler(NEW.id);
    RETURN NEW;
END $$;

REVOKE ALL ON FUNCTION nllint_seed_default_labeler(bigint), nllint_seed_user_labeler() FROM PUBLIC;
DROP TRIGGER IF EXISTS seed_default_labeler ON users;
CREATE TRIGGER seed_default_labeler AFTER INSERT ON users
FOR EACH ROW EXECUTE FUNCTION nllint_seed_user_labeler();

DO $$
BEGIN
    PERFORM public.nllint_seed_default_labeler(id) FROM public.users;
END $$;

CREATE TABLE IF NOT EXISTS agent_trajectories (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id text PRIMARY KEY CHECK (id ~ '^[0-9a-f]{32}$'),
    run_id bigint NOT NULL,
    labeler_name text NOT NULL,
    started_at timestamptz NOT NULL,
    failed boolean NOT NULL,
    langfuse_trace_id text,
    events jsonb NOT NULL,
    FOREIGN KEY (user_id,run_id) REFERENCES runs(user_id,id)
);

CREATE TABLE IF NOT EXISTS agent_requests (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    labeler_id bigint NOT NULL,
    labeler jsonb NOT NULL,
    origin text NOT NULL,
    key_id bigint,
    optimization jsonb,
    reviewer_evaluation jsonb,
    idempotency_key uuid,
    request_fingerprint text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id,id),
    FOREIGN KEY (user_id,labeler_id) REFERENCES agentic_labelers(user_id,id)
);
ALTER TABLE agent_requests ADD COLUMN IF NOT EXISTS trigger_run_id bigint REFERENCES runs(id);
ALTER TABLE agent_requests ADD COLUMN IF NOT EXISTS trigger_candidates jsonb;
CREATE UNIQUE INDEX IF NOT EXISTS agent_requests_by_trigger_run ON agent_requests(trigger_run_id)
    WHERE trigger_run_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS agent_requests_by_labeler ON agent_requests (user_id,labeler_id);
CREATE UNIQUE INDEX IF NOT EXISTS agent_requests_by_idempotency_key
    ON agent_requests (user_id,labeler_id,idempotency_key) WHERE idempotency_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS agent_request_items (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    request_id bigint NOT NULL,
    position integer NOT NULL,
    run_id bigint,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','completed','failed','cancelled')),
    result jsonb,
    PRIMARY KEY (request_id,position),
    FOREIGN KEY (user_id,request_id) REFERENCES agent_requests(user_id,id),
    FOREIGN KEY (user_id,run_id) REFERENCES runs(user_id,id)
);
CREATE INDEX IF NOT EXISTS agent_request_pending ON agent_request_items (user_id,request_id,position) WHERE status='pending';
CREATE INDEX IF NOT EXISTS agent_request_pending_run ON agent_request_items (run_id) WHERE status='pending';

CREATE TABLE IF NOT EXISTS annotation_history (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    pair_id bigint NOT NULL,
    start_line integer,
    end_line integer,
    decision boolean,
    labeler_identity jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (user_id,pair_id) REFERENCES file_rules(user_id,id)
);
CREATE INDEX IF NOT EXISTS annotation_history_pair ON annotation_history (pair_id,id DESC);

CREATE TABLE IF NOT EXISTS eval_sets (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id,id),
    UNIQUE (user_id,name)
);
CREATE TABLE IF NOT EXISTS eval_examples (
    user_id bigint NOT NULL DEFAULT nllint_user_id() REFERENCES users(id),
    set_id bigint NOT NULL,
    trace_id text NOT NULL,
    run_id bigint NOT NULL,
    reference jsonb NOT NULL,
    PRIMARY KEY (set_id,run_id,trace_id),
    FOREIGN KEY (user_id,set_id) REFERENCES eval_sets(user_id,id),
    FOREIGN KEY (user_id,run_id) REFERENCES runs(user_id,id),
    CONSTRAINT eval_examples_trace_run_fk
        FOREIGN KEY (trace_id,run_id) REFERENCES trace_runs(trace_id,run_id)
);


-- These tables contain control-plane indexes only and are readable through the functions below.
CREATE TABLE IF NOT EXISTS api_key_directory (
    digest text PRIMARY KEY,
    user_id bigint NOT NULL,
    key_id bigint NOT NULL,
    FOREIGN KEY (user_id,key_id) REFERENCES api_keys(user_id,id)
);
CREATE TABLE IF NOT EXISTS provider_budget (
    provider text PRIMARY KEY CHECK (provider IN ('decision','ranges','agent')),
    next_at timestamptz NOT NULL
);
ALTER TABLE provider_budget
    ADD COLUMN IF NOT EXISTS cooldown_until timestamptz NOT NULL DEFAULT '-infinity',
    ADD COLUMN IF NOT EXISTS backoff_seconds integer NOT NULL DEFAULT 0;


CREATE OR REPLACE FUNCTION nllint_index_key() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog
AS $$
BEGIN
    IF NEW.revoked_at IS NULL THEN
        INSERT INTO public.api_key_directory(digest,user_id,key_id)
        VALUES (NEW.digest,NEW.user_id,NEW.id) ON CONFLICT DO NOTHING;
    ELSE
        DELETE FROM public.api_key_directory WHERE digest=NEW.digest;
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS index_key ON api_keys;
CREATE TRIGGER index_key AFTER INSERT OR UPDATE OF revoked_at ON api_keys
FOR EACH ROW EXECUTE FUNCTION nllint_index_key();

CREATE OR REPLACE FUNCTION nllint_lookup_key(candidate text)
RETURNS TABLE(user_id bigint,key_id bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog
AS $$ SELECT d.user_id,d.key_id FROM public.api_key_directory d WHERE d.digest=candidate $$;

CREATE OR REPLACE FUNCTION nllint_register_user(user_id bigint) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog
AS $$ INSERT INTO public.users(id) VALUES (user_id) ON CONFLICT DO NOTHING $$;

CREATE OR REPLACE FUNCTION nllint_worker_users() RETURNS SETOF bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog
AS $$ SELECT id FROM public.users ORDER BY id $$;

CREATE OR REPLACE FUNCTION nllint_reserve_provider(provider_name text, interval_seconds double precision)
RETURNS double precision
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog
AS $$
DECLARE
    reserved timestamptz;
    current_time_at_lock timestamptz;
BEGIN
    IF interval_seconds <= 0 OR interval_seconds > 60 THEN
        RAISE EXCEPTION 'invalid provider reservation interval';
    END IF;
    INSERT INTO public.provider_budget(provider,next_at)
        VALUES (provider_name,'-infinity') ON CONFLICT DO NOTHING;
    SELECT greatest(next_at,cooldown_until) INTO STRICT reserved
    FROM public.provider_budget WHERE provider=provider_name FOR UPDATE;
    current_time_at_lock := clock_timestamp();
    IF reserved > current_time_at_lock THEN
        RETURN EXTRACT(epoch FROM reserved-current_time_at_lock);
    END IF;
    UPDATE public.provider_budget SET next_at=current_time_at_lock+make_interval(secs => interval_seconds)
    WHERE provider=provider_name;
    RETURN 0;
END $$;

CREATE OR REPLACE FUNCTION nllint_backoff_provider(provider_name text, retry_at timestamptz)
RETURNS double precision
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog
AS $$
DECLARE
    cooldown timestamptz;
    backoff integer;
    current_time_at_lock timestamptz;
BEGIN
    INSERT INTO public.provider_budget(provider,next_at)
        VALUES (provider_name,'-infinity') ON CONFLICT DO NOTHING;
    SELECT cooldown_until,backoff_seconds INTO STRICT cooldown,backoff
    FROM public.provider_budget WHERE provider=provider_name FOR UPDATE;
    current_time_at_lock := clock_timestamp();

    -- In-flight requests can return several 429s during a single cooldown.
    -- Count them once, but honor any later Retry-After deadline.
    IF cooldown <= current_time_at_lock THEN
        backoff := CASE WHEN cooldown <= current_time_at_lock - interval '1 minute'
                        THEN 1 ELSE least(60, 2 * backoff) END;
        cooldown := current_time_at_lock + make_interval(secs => backoff);
    END IF;
    cooldown := greatest(cooldown, retry_at);
    UPDATE public.provider_budget SET cooldown_until=cooldown,backoff_seconds=backoff
    WHERE provider=provider_name;
    RETURN EXTRACT(epoch FROM cooldown-current_time_at_lock);
END $$;

REVOKE ALL ON FUNCTION nllint_index_key(), nllint_lookup_key(text), nllint_register_user(bigint),
    nllint_worker_users(), nllint_reserve_provider(text,double precision),
    nllint_backoff_provider(text,timestamptz) FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO nllint_runtime;
GRANT EXECUTE ON FUNCTION nllint_lookup_key(text), nllint_register_user(bigint),
    nllint_worker_users(), nllint_reserve_provider(text,double precision),
    nllint_backoff_provider(text,timestamptz) TO nllint_runtime;

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY[
        'projects','api_keys','streams','texts','file_rules','traces','provider_versions',
        'runs','trace_runs','questions','range_candidates','range_annotations',
        'provider_requests','provider_request_results','agentic_labelers','agentic_labels',
        'annotation_history','eval_sets','eval_examples','agent_requests','agent_request_items','agent_trajectories'
    ] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('DROP POLICY IF EXISTS owner_isolation ON public.%I', relation);
        EXECUTE format(
            'CREATE POLICY owner_isolation ON public.%I USING (user_id = public.nllint_user_id())
             WITH CHECK (user_id = public.nllint_user_id())', relation
        );
        EXECUTE format('GRANT SELECT, INSERT, UPDATE ON public.%I TO nllint_runtime', relation);
    END LOOP;
END $$;
GRANT USAGE ON SEQUENCE agent_requests_id_seq, agentic_labelers_id_seq, annotation_history_id_seq, eval_sets_id_seq TO nllint_runtime;
REVOKE UPDATE ON annotation_history, eval_sets, eval_examples, agent_trajectories FROM nllint_runtime;
GRANT DELETE ON range_annotations, agentic_labels TO nllint_runtime;
GRANT USAGE ON SEQUENCE projects_id_seq, api_keys_id_seq, file_rules_id_seq,
    provider_versions_id_seq, runs_id_seq, provider_requests_id_seq TO nllint_runtime;

-- Project routing is the editable pointer. Snapshots and their request ledger are append-only.
CREATE OR REPLACE FUNCTION nllint_reject_provider_history_change() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '55000';
END $$;

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['provider_versions','provider_requests','provider_request_results'] LOOP
        EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON public.%I FROM nllint_runtime', relation);
        EXECUTE format('DROP TRIGGER IF EXISTS provider_history_append_only ON public.%I', relation);
        EXECUTE format(
            'CREATE TRIGGER provider_history_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
             ON public.%I FOR EACH STATEMENT EXECUTE FUNCTION public.nllint_reject_provider_history_change()',
             relation
        );
    END LOOP;
END $$;
