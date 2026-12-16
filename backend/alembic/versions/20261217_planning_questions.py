"""Add a workflow-wide budget for canonical planning clarification."""
from alembic import op
from alembic.util import CommandError

revision = "20261217_planning_questions"
down_revision = "20261217_supplemental_ops"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE public.workflow_requests ADD COLUMN planning_question_round integer
      NOT NULL DEFAULT 0 CHECK (planning_question_round BETWEEN 0 AND 3);
    ALTER TABLE public.clarification_questions
      DROP CONSTRAINT clarification_questions_counter_group_check,
      DROP CONSTRAINT clarification_questions_kind_check,
      ADD CONSTRAINT clarification_questions_kind_check CHECK (
        (kind = 'planning_interaction' AND counter_group = 'planning_interaction')
        OR (kind = 'trip_request' AND counter_group = 'trip_request')
        OR (kind IN ('destination_info', 'destination_choice') AND counter_group = 'destination')
      ),
      ADD CONSTRAINT planning_question_payload CHECK (
        kind <> 'planning_interaction' OR
        (payload->'interaction'->>'question_id') IS NOT DISTINCT FROM question_id::text
      );
    CREATE UNIQUE INDEX clarification_questions_workflow_open_idx
      ON public.clarification_questions(request_id) WHERE status = 'open';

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
        IF NEW.round <> e.destination_round + 1 OR NEW.round > e.max_destination_rounds THEN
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

    CREATE OR REPLACE FUNCTION public.guard_canonical_question() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE rebind boolean;
    BEGIN
      rebind := OLD.kind = 'planning_interaction' AND OLD.status = 'open' AND NEW.status = 'open'
        AND (NEW.payload #- '{interaction,input_revision}') = (OLD.payload #- '{interaction,input_revision}')
        AND (NEW.payload->'interaction'->>'input_revision')::integer
          > (OLD.payload->'interaction'->>'input_revision')::integer;
      IF (to_jsonb(NEW) - 'status' - 'payload') IS DISTINCT FROM (to_jsonb(OLD) - 'status' - 'payload')
        OR ((NEW.payload - 'status') IS DISTINCT FROM (OLD.payload - 'status') AND NOT coalesce(rebind, false))
        OR (NEW.status <> OLD.status AND (OLD.status <> 'open' OR NEW.status NOT IN ('answered','cancelled','superseded'))) THEN
        RAISE EXCEPTION 'Issued question snapshot is immutable';
      END IF;
      RETURN NEW;
    END $$;
    """)


def downgrade():
    raise CommandError("Canonical planning answers cannot be discarded by downgrade")
