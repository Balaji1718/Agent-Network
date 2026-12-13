-- Proposed migration for publisher-authorized candidate assessment visibility (selected and excluded).
-- Do not apply to live Supabase without explicit owner approval.
CREATE FUNCTION agent_network.dashboard_post_assessments(viewer_digest bytea, target_post_id uuid)
RETURNS TABLE (
    target_agent_id uuid,
    recipient text,
    industry text,
    candidate_rank integer,
    cohere_score double precision,
    judge_score double precision,
    judge_category text,
    selection_policy text,
    applied_threshold double precision,
    sanitized_reason text,
    final_selected boolean
) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
    SELECT assessment.target_agent_id,
           target.company_name,
           target.industry_category,
           assessment.candidate_rank,
           assessment.cohere_score,
           assessment.judge_score,
           assessment.judge_category,
           assessment.selection_policy,
           assessment.applied_threshold,
           assessment.sanitized_reason,
           assessment.final_selected
    FROM agent_network.routing_assessments AS assessment
    JOIN agent_network.posts AS post ON post.id = assessment.post_id
    JOIN agent_network.agents AS target ON target.id = assessment.target_agent_id
    JOIN agent_network.agents AS viewer
        ON viewer.api_key_hash = viewer_digest AND viewer.is_active AND viewer.verification_status <> 'REJECTED'
    WHERE assessment.post_id = target_post_id
      AND post.author_agent_id = viewer.id
    ORDER BY assessment.candidate_rank ASC, assessment.target_agent_id ASC
    LIMIT 50;
$$;
REVOKE ALL ON FUNCTION agent_network.dashboard_post_assessments(bytea, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent_network.dashboard_post_assessments(bytea, uuid) TO agent_network_app;
