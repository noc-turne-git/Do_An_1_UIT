import type { ChatQuestion } from './chatApi'

export const gardenScope = 'scenic_garden_admission'

export function asksForBasicGardenTicket(question: NonNullable<ChatQuestion['interaction']>) {
  const { evidence, fields, issue } = question
  const scopes = evidence.service_scopes
  return issue === 'PRICE_FACTS' && Array.isArray(scopes) && scopes.length === 1 && scopes[0] === gardenScope
    && fields.includes('service_scope') && fields.every((field) => field === 'service_scope' || field === 'rate_index')
    && (!Array.isArray(evidence.rate_indexes) || evidence.rate_indexes.length === 0)
}
