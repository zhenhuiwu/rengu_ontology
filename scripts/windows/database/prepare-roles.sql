DO $guard$
BEGIN
    IF EXISTS (
        SELECT FROM pg_roles
        WHERE rolname IN ('rengu_ontology_scoped', 'rengu_app', 'rengu_ontology_qa_da34cf5c')
          AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
               OR (rolname = 'rengu_ontology_scoped' AND rolcanlogin)
               OR (rolname = 'rengu_app' AND NOT rolinherit))
    ) THEN
        RAISE EXCEPTION 'Existing platform roles have incompatible privileges';
    END IF;
    IF EXISTS (
        SELECT FROM pg_roles AS qa CROSS JOIN pg_roles AS runtime
        WHERE qa.rolname = 'rengu_ontology_qa_da34cf5c' AND runtime.rolname = 'rengu_ontology_scoped'
          AND pg_has_role(qa.oid, runtime.oid, 'MEMBER')
    ) THEN
        RAISE EXCEPTION 'The QA role must not inherit the write-capable runtime role';
    END IF;
END;
$guard$;

SELECT format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS', role_name)
FROM unnest(ARRAY['rengu_ontology_scoped', 'eval_mirror_ro', 'rengu_deep_device_w16_source', 'rengu_ontology_qa_da34cf5c']) AS roles(role_name)
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role_name)
\gexec

SELECT 'CREATE ROLE rengu_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rengu_app')
\gexec

GRANT rengu_ontology_scoped TO rengu_app;
ALTER ROLE rengu_ontology_qa_da34cf5c SET default_transaction_read_only = on;
SELECT format('GRANT CONNECT ON DATABASE %I TO rengu_app, rengu_ontology_qa_da34cf5c', current_database())
\gexec
