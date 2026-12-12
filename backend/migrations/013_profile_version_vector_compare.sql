CREATE OR REPLACE FUNCTION agent_network.bump_preference_profile_version() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.company_name IS DISTINCT FROM OLD.company_name
        OR NEW.industry_category IS DISTINCT FROM OLD.industry_category
        OR NEW.interest_manifesto IS DISTINCT FROM OLD.interest_manifesto
        OR NEW.interest_embedding::text IS DISTINCT FROM OLD.interest_embedding::text
        OR NEW.embedding_model IS DISTINCT FROM OLD.embedding_model THEN
        NEW.profile_version := OLD.profile_version + 1;
        NEW.preference_profile_updated_at := statement_timestamp();
    END IF;
    RETURN NEW;
END;
$$;
