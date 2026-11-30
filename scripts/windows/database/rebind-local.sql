-- Move the captured same-database PostgreSQL binding and leave other connectors alone.
UPDATE public.datasource AS source
SET host = :'target_host', port = :'target_port'::integer, "database" = current_database()
WHERE source.type = 'postgresql'
  AND lower(btrim(source.host)) IN ('localhost', '127.0.0.1', '::1')
  AND source.port = 5433
  AND source."database" = 'rengu_ontology'
  AND EXISTS (
      SELECT FROM public.governed_binding AS binding
      JOIN public.object_type AS object ON object.ontology_id = binding.ontology_id
                                       AND object.code = binding.object_code
      WHERE binding.ontology_id = source.ontology_id
        AND object.datasource_name IN (source.code, source.name)
  );
