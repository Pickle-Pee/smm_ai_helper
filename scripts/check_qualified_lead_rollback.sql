-- Run against the worker database while all graph-producing ingress is held.
BEGIN READ ONLY;

SELECT
    count(*) FILTER (WHERE plan.run_id IS NULL) AS missing_active_plan,
    count(*) FILTER (WHERE jsonb_path_exists(
        plan.compiled_plan_json,
        '$.nodes[*].context_packet.known_facts[*] ? (@.label == "strategy_qualified_lead_definition")'
    ) OR jsonb_path_exists(
        plan.compiled_plan_json,
        '$.nodes[*].context_packet.relevant_project_context[*] ? (@.label == "strategy_qualified_lead_definition")'
    )) AS candidate_required_graphs
FROM marketing_runs AS run
LEFT JOIN orchestration_plans AS plan ON plan.run_id = run.run_id AND plan.status = 'active'
WHERE run.workflow_type = 'orchestration_graph.v1' AND run.status IN ('queued', 'running');

COMMIT;
