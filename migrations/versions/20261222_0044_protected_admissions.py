"""Fence incompatible native admissions and graph lease acquisition.

This is a protocol check for mixed binaries, not an authorization boundary.
Old clients cannot present a transaction-local capability by accident.
"""
from alembic import op

revision = "20261222_0044"
down_revision = "20261221_0043"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION check_native_admission() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            owner integer;
        BEGIN
            IF TG_TABLE_NAME = 'marketing_runs' THEN
                owner := NEW.user_id;
            ELSE
                SELECT owner_id INTO STRICT owner FROM project_sessions WHERE session_id = NEW.session_id;
            END IF;
            IF current_setting('brenvio.native_owner', true) IS DISTINCT FROM owner::text
               AND EXISTS (SELECT FROM native_operation_markers
                           WHERE owner_id = owner AND expires_at >= timezone('UTC', clock_timestamp())) THEN
                RAISE EXCEPTION 'native marker reader required';
            END IF;
            RETURN NEW;
        END $$""")
    # AFTER INSERT skips ON CONFLICT DO NOTHING for already admitted reads.
    op.execute("""
        CREATE TRIGGER check_native_run AFTER INSERT ON marketing_runs
        FOR EACH ROW WHEN (
            NEW.workflow_type IN ('copilot_execution.v1','chat_execution.v1','telegram_image.v1')
            AND NEW.status IN ('running','queued'))
        EXECUTE FUNCTION check_native_admission()""")
    op.execute("""
        CREATE TRIGGER check_native_revision AFTER UPDATE OF status ON marketing_runs
        FOR EACH ROW WHEN (NEW.workflow_type = 'copilot_execution.v1' AND NEW.status = 'running'
            AND OLD.status = 'needs_input') EXECUTE FUNCTION check_native_admission()""")
    op.execute("""
        CREATE TRIGGER check_native_turn AFTER INSERT ON project_discussion_turns
        FOR EACH ROW EXECUTE FUNCTION check_native_admission()""")
    op.execute("""
        CREATE FUNCTION check_graph_lease() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF current_setting('brenvio.graph_job', true) IS DISTINCT FROM NEW.job_id
               AND EXISTS (SELECT FROM jobs j JOIN marketing_runs r ON r.run_id = j.marketing_run_id
                           WHERE j.job_id = NEW.job_id AND r.workflow_type = 'orchestration_graph.v1'
                             AND r.input_json ? 'graph_checkpoint_v1') THEN
                RAISE EXCEPTION 'graph checkpoint reader required';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("""
        CREATE TRIGGER check_graph_lease AFTER UPDATE OF claim_token ON job_executions
        FOR EACH ROW WHEN (NEW.claim_token IS NOT NULL AND NEW.claim_token IS DISTINCT FROM OLD.claim_token)
        EXECUTE FUNCTION check_graph_lease()""")


def downgrade():
    op.execute("LOCK TABLE marketing_runs, native_operation_markers, graph_response_checkpoints IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM native_operation_markers)
               OR EXISTS (SELECT FROM graph_response_checkpoints)
               OR EXISTS (SELECT FROM marketing_runs WHERE workflow_type = 'orchestration_graph.v1'
                          AND input_json ? 'graph_checkpoint_v1' AND status IN ('queued','running')) THEN
                RAISE EXCEPTION 'drain protected operations before downgrade';
            END IF;
        END $$""")
    op.execute("DROP TRIGGER check_graph_lease ON job_executions")
    op.execute("DROP FUNCTION check_graph_lease()")
    op.execute("DROP TRIGGER check_native_turn ON project_discussion_turns")
    op.execute("DROP TRIGGER check_native_revision ON marketing_runs")
    op.execute("DROP TRIGGER check_native_run ON marketing_runs")
    op.execute("DROP FUNCTION check_native_admission()")
