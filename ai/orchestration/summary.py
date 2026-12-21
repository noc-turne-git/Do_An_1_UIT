"""Validate summarizer output against this conversation's permitted sources."""
from ai.schemas.chat_memory import MemoryMessage, RollingSummary


def validate_summary(summary: RollingSummary, previous: RollingSummary | None,
                     batch: tuple[MemoryMessage, ...]) -> None:
    sources = {message.sequence: message for message in batch}
    observed_states = {item.reference_id: item.status for message in batch for item in message.evidence if item.status}
    states = {}
    for section in RollingSummary.model_fields:
        retained = getattr(previous, section) if previous else ()
        seen = set()
        for entry in getattr(summary, section):
            identity = (entry.reference_id, entry.text)
            if identity in seen:
                raise ValueError(f'{section}: duplicate entry')
            seen.add(identity)
            if entry.status and entry.reference_id:
                old_status = states.setdefault(entry.reference_id, entry.status)
                if old_status != entry.status or observed_states.get(entry.reference_id, entry.status) != entry.status:
                    raise ValueError(f'{section}: conflicting status for {entry.reference_id}')
            if section in {'pending_actions', 'next_steps'} and (
                entry.status in {'completed', 'cancelled'}
                or observed_states.get(entry.reference_id) in {'completed', 'cancelled'}
            ):
                raise ValueError(f'{section}: closed actions cannot remain open')
            if entry in retained:
                continue
            unknown = set(entry.source_seqs) - sources.keys()
            if unknown:
                raise ValueError(f'{section}: unknown sources {sorted(unknown)}')
            cited = [sources[seq] for seq in entry.source_seqs]
            evidence = [item for source in cited for item in source.evidence
                        if item.reference_id == entry.reference_id]
            if section == 'user_needs' and any(source.role != 'user' for source in cited):
                raise ValueError('user_needs requires user message sources')
            if entry.reference_id and not evidence:
                raise ValueError(f'{section}: reference must match evidence from a cited source')
            if entry.status and not any(item.status == entry.status for item in evidence):
                raise ValueError(f'{section}: status must match evidence from a cited source')
            if section == 'verified_facts' and not any(item.fact == entry.text for item in evidence):
                raise ValueError('verified_facts requires an exact match to supplied evidence')
    if previous:
        still_open = {entry.reference_id for entry in previous.pending_actions
                      if entry.reference_id and entry.status == 'pending'
                      and observed_states.get(entry.reference_id, 'pending') == 'pending'}
        remaining = {entry.reference_id for entry in summary.pending_actions if entry.status == 'pending'}
        if missing := still_open - remaining:
            raise ValueError(f'pending_actions: missing still-open references {sorted(missing)}')
