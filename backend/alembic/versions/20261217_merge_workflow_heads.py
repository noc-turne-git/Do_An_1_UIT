"""Unify destination consultation and Multi-Agent clarification migrations."""
from alembic import op
from alembic.util import CommandError

revision = "20261217_merge_workflow_heads"
down_revision = ("20261211_clarification_places", "20261217_planning_questions")
branch_labels = None
depends_on = None


def upgrade():
    # Both parent histories install this trigger function. Apply the combined
    # policy once both parents have run, regardless of their upgrade order.
    op.execute("""
    CREATE OR REPLACE FUNCTION public.issue_canonical_question() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE w public.workflow_requests; e public.destination_episodes;
    BEGIN
      SELECT * INTO w FROM public.workflow_requests WHERE request_id=NEW.request_id FOR UPDATE;
      SELECT * INTO e FROM public.destination_episodes WHERE episode_id=NEW.episode_id FOR UPDATE;
      IF w.status IN ('failed','completed') OR w.active_episode_id IS DISTINCT FROM NEW.episode_id OR e.status <> 'active' THEN
        RAISE EXCEPTION 'Question requires active workflow episode';
      END IF;
      IF NEW.status <> 'open' OR (e.final_resolve_status <> 'not_started' AND
          NOT (NEW.counter_group = 'planning_interaction' AND e.final_resolve_status = 'completed')) THEN
        RAISE EXCEPTION 'Question issuance is closed';
      END IF;
      IF NEW.payload->>'intent_snapshot' IS DISTINCT FROM e.selection_policy->>'selection_intent' THEN
        RAISE EXCEPTION 'Question intent differs from episode';
      END IF;
      IF NEW.counter_group = 'destination' THEN
        IF NEW.round <> e.destination_round + 1 OR (NEW.kind <> 'destination_choice'
           AND NEW.round > e.max_destination_rounds) THEN
          RAISE EXCEPTION 'Destination budget exhausted or stale round';
        END IF;
        UPDATE public.destination_episodes SET destination_round=NEW.round WHERE episode_id=NEW.episode_id;
        UPDATE public.workflow_requests SET destination_round=NEW.round WHERE request_id=NEW.request_id;
      ELSIF NEW.counter_group = 'planning_interaction' THEN
        IF NEW.round <> w.planning_question_round + 1 OR NEW.round > 3 THEN
          RAISE EXCEPTION 'Planning question budget exhausted or stale round';
        END IF;
        UPDATE public.workflow_requests SET planning_question_round=NEW.round WHERE request_id=NEW.request_id;
      ELSE
        IF NEW.round <> w.clarification_round + 1 OR NEW.round > w.max_clarification_rounds THEN
          RAISE EXCEPTION 'Trip request budget exhausted or stale round';
        END IF;
        UPDATE public.workflow_requests SET clarification_round=NEW.round WHERE request_id=NEW.request_id;
      END IF;
      RETURN NEW;
    END $$;

    """)


def downgrade():
    raise CommandError("The merged question policy cannot be split after issuance")
