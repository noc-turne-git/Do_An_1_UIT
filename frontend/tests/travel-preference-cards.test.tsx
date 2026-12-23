import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { TravelPreferencesManagementCard } from '../src/features/chat/components/TravelPreferencesManagementCard'
import { TripPreferenceSuggestionCard, NextTripOfferCard } from '../src/features/chat/components/TripPreferenceCards'
import type { ManagementCard, NextTripOffer, SuggestionCard } from '../src/features/chat/services/chatApi'

afterEach(cleanup)
const expires_at = new Date(Date.now() + 60000).toISOString()

it('sends only the server proposal ID on preference confirmation', () => {
  const card: ManagementCard = { card_id: 'card', revision: 2, expires_at, status: 'pending', group: 'foodPreferences',
    next_cursor: null, command: null, before: 'Local street food', after: 'Coffee shops',
    inventory: { items: [], review_paths: [], legacy_values: {}, revision: 'revision', path_revisions: {}, paths: {} } }
  const onAnswer = vi.fn()
  render(<TravelPreferencesManagementCard card={card} revision={2} disabled={false} onAction={vi.fn()} onAnswer={onAnswer} />)
  expect(screen.getByText(/Local street food/)).toBeTruthy()
  expect(screen.getByText(/Coffee shops/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
  expect(onAnswer).toHaveBeenCalledWith({ proposal_id: 'card', decision: 'confirm' }, 2)
})

it('lists legacy notes and displays a focused confirmation for a new preference', () => {
  const path = 'foodPreferences.restaurants'
  const dietPath = 'foodPreferences.dietaryRestrictions'
  const budgetPath = 'travelStyle.budget'
  const splurgePath = 'travelStyle.splurges'
  const budgetNote = 'Budget philosophy: $$ Sensibly priced · Sometimes splurges on: Stay, Experiences'
  const inventory = { items: [], review_paths: [path], legacy_values: { [path]: ['Coffee shops'] },
    legacy_rows: { Food: ['Dietary restrictions: Vegan', 'Dietary restrictions: Ask the chef'], Budget: [budgetNote] },
    revision: 'revision', path_revisions: {},
    paths: {
      [path]: { overlay: 'Food', choices: ['Local street food'], multiple: true, other: null, text_limit: 0 },
      [dietPath]: { overlay: 'Food', choices: ['Vegan'], multiple: true, other: null, text_limit: 0 },
      [budgetPath]: { overlay: 'Budget', choices: ['$$ Sensibly priced'], multiple: false, other: null, text_limit: 0 },
      [splurgePath]: { overlay: 'Budget', choices: ['Stay', 'Experiences'], multiple: true, other: null, text_limit: 0 },
    } }
  const listed: ManagementCard = { card_id: 'list', revision: 2, expires_at, status: 'listed', group: 'foodPreferences',
    next_cursor: null, command: null, before: null, after: null, inventory }
  const props = { revision: 5, disabled: false, onAction: vi.fn(), onAnswer: vi.fn() }
  const { rerender } = render(<TravelPreferencesManagementCard
    card={{ ...listed, expires_at: '2020-01-01T00:00:00Z' }} {...props} />)
  expect(screen.getByText('Dietary restrictions: Vegan')).toBeTruthy()
  expect(screen.getByText('Dietary restrictions: Ask the chef')).toBeTruthy()
  expect(screen.getByText(budgetNote)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Edit item 1 in Budget' }))
  expect(screen.getByDisplayValue(budgetNote)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Preview changes' }))
  expect(props.onAction).toHaveBeenLastCalledWith({
    card_id: 'list', legacy_note: { group: 'Budget', index: 0, value: budgetNote }
  }, 2)
  expect(screen.queryByRole('button', { name: 'Reload' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Review' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Edit item 1 in Food' }))
  fireEvent.change(screen.getByRole('textbox', { name: 'Preference note' }), { target: { value: 'Vegan khi đi du lịch' } })
  fireEvent.click(screen.getByRole('button', { name: 'Preview changes' }))
  expect(props.onAction).toHaveBeenLastCalledWith({
    card_id: 'list', legacy_note: { group: 'Food', index: 0, value: 'Vegan khi đi du lịch' }
  }, 2)
  fireEvent.click(screen.getByRole('button', { name: 'Delete item 1 in Food' }))
  expect(props.onAction).toHaveBeenLastCalledWith({ card_id: 'list', legacy_note: { group: 'Food', index: 0, value: null } }, 2)
  rerender(<TravelPreferencesManagementCard key="proposal" card={{ ...listed, card_id: 'proposal', status: 'pending',
    command: { action: 'add', path, value: 'Local street food' }, after: 'Local street food' }} {...props} revision={2} />)
  expect(screen.getByRole('heading', { name: 'Add preference' })).toBeTruthy()
  expect(screen.getByText('Food › Dining style')).toBeTruthy()
  expect(screen.getByText('Local street food')).toBeTruthy()
  expect(screen.queryByText('Dietary restrictions: Vegan')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(props.onAnswer).toHaveBeenCalledWith({ proposal_id: 'proposal', decision: 'cancel' }, 2)
})

it.each([
  ['wrappingUp.activities', { option: 'Other', text: 'concert' } as const, 'Favorite activities', 'Other: concert'],
  ['wrappingUp.notes', 'concert', 'Notes', 'concert'],
] as const)('shows where the %s proposal will be saved', (path, value, field, preview) => {
  const card: ManagementCard = { card_id: 'proposal', revision: 2, expires_at, status: 'pending', group: 'wrappingUp',
    next_cursor: null, command: { action: 'add', path, value }, before: null, after: value,
    inventory: { items: [], review_paths: [], legacy_values: {}, revision: 'revision', path_revisions: {},
      paths: { [path]: { overlay: 'Interests', choices: [], multiple: true, other: null, text_limit: 0 } } } }
  render(<TravelPreferencesManagementCard card={card} revision={2} disabled={false} onAction={vi.fn()} onAnswer={vi.fn()} />)
  expect(screen.getByText(`Interests › ${field}`)).toBeTruthy()
  expect(screen.getByText(preview)).toBeTruthy()
})

it('displays English editor labels and submits the original option value', () => {
  const path = 'travelStyle.companions'
  const card: ManagementCard = { card_id: 'list', revision: 2, expires_at, status: 'listed', group: 'travelStyle',
    next_cursor: null, command: null, before: null, after: null,
    inventory: { items: [{ path, value: 'Solo', id: 'item', revision: 'item-revision' }], review_paths: [],
      legacy_values: {}, revision: 'revision', path_revisions: { [path]: 'path-revision' },
      paths: { [path]: { overlay: 'Travel party', choices: ['Solo', 'Friends'], multiple: true, other: null, text_limit: 0 } } } }
  const onAction = vi.fn()
  render(<TravelPreferencesManagementCard card={card} revision={2} disabled={false} onAction={onAction} onAnswer={vi.fn()} />)
  expect(screen.getByText('Travel party')).toBeTruthy()
  expect(screen.getByText('Solo')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Edit Solo' }))
  expect(screen.getByRole('option', { name: 'Friends' })).toBeTruthy()
  fireEvent.change(screen.getByRole('combobox', { name: 'Preference value' }), { target: { value: 'Friends' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(onAction).toHaveBeenCalledWith({ card_id: 'list',
    command: { action: 'update', path, item_id: 'item', expected_revision: 'item-revision', value: 'Friends' } }, 2)
})

it('puts a saved Next trip above the other preference groups', () => {
  const card: ManagementCard = { card_id: 'list', revision: 2, expires_at, status: 'listed', group: null,
    next_cursor: null, command: null, before: null, after: null,
    inventory: {
      items: [
        { path: 'foodPreferences.restaurants', value: 'Coffee shops', id: 'food', revision: 'item-revision' },
        { path: 'nextTrip', value: { hasTrip: true, destination: 'Sài Gòn' }, id: 'next', revision: 'item-revision' },
      ],
      review_paths: [], legacy_values: {}, legacy_rows: { Interests: ['Live music'] },
      revision: 'revision', path_revisions: {},
      paths: {
        'foodPreferences.restaurants': { overlay: 'Food', choices: ['Coffee shops'], multiple: true, other: null, text_limit: 0 },
        nextTrip: { overlay: '', choices: [], multiple: false, other: null, text_limit: 0 },
      },
    } }
  const props = { revision: 2, disabled: false, onAction: vi.fn(), onAnswer: vi.fn() }
  const { rerender } = render(<TravelPreferencesManagementCard card={card} {...props} />)
  const groups = () => within(screen.getByRole('region', { name: 'Travel preferences' }))
    .getAllByRole('heading', { level: 4 }).map(heading => heading.textContent)
  expect(groups()).toEqual(['Next trip', 'Interests', 'Food'])

  rerender(<TravelPreferencesManagementCard {...props} card={{
    ...card, inventory: { ...card.inventory, items: [card.inventory.items[0]] },
  }} />)
  expect(groups()).toEqual(['Interests', 'Food'])
})

it('shows the upcoming trip summary and editor in English', () => {
  const card: ManagementCard = { card_id: 'list', revision: 2, expires_at, status: 'listed', group: 'nextTrip',
    next_cursor: null, command: null, before: null, after: null,
    inventory: { items: [{ path: 'nextTrip', value: { hasTrip: true, destination: 'Huế' }, id: 'next', revision: 'item-revision' }],
      review_paths: [], legacy_values: {}, revision: 'revision', path_revisions: { nextTrip: 'path-revision' },
      paths: { nextTrip: { overlay: '', choices: [], multiple: false, other: null, text_limit: 0 } } } }
  render(<TravelPreferencesManagementCard card={card} revision={2} disabled={false} onAction={vi.fn()} onAnswer={vi.fn()} />)
  const nextTrip = within(screen.getByRole('region', { name: 'Next trip' }))
  expect(nextTrip.getByRole('heading', { name: 'Next trip' })).toBeTruthy()
  expect(nextTrip.getByText('Huế')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Edit Huế' }))
  expect(screen.getByRole('heading', { name: 'Do you have plans for your next trip?' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Yes' }))
  expect(screen.getByRole('textbox', { name: 'Trip description' })).toBeTruthy()
  expect(screen.getByRole('button', { name: /Destination\s*Huế/ })).toBeTruthy()
  expect(screen.getByRole('button', { name: /Choose dates/ })).toBeTruthy()
  expect(screen.getByRole('button', { name: /Add travelers/ })).toBeTruthy()
})

it.each([{ hasTrip: false }, { hasTrip: null, destination: '', adults: 0 }])(
  'shows the Next trip empty state and lets Add next trip replace an empty entry (%j)',
  value => {
    const card: ManagementCard = { card_id: 'list', revision: 2, expires_at, status: 'listed', group: 'nextTrip',
      next_cursor: null, command: null, before: null, after: null,
      inventory: { items: [{ path: 'nextTrip', value, id: 'next', revision: 'item-revision' }],
        review_paths: [], legacy_values: {}, revision: 'revision', path_revisions: { nextTrip: 'path-revision' },
        paths: { nextTrip: { overlay: '', choices: [], multiple: false, other: null, text_limit: 0 } } } }
    const onAction = vi.fn()
    render(<TravelPreferencesManagementCard card={card} revision={2} disabled={false} onAction={onAction} onAnswer={vi.fn()} />)
    const nextTrip = within(screen.getByRole('region', { name: 'Next trip' }))
    expect(nextTrip.getByRole('heading', { name: 'Next trip' })).toBeTruthy()
    expect(nextTrip.getByText('No upcoming trip saved yet.')).toBeTruthy()
    fireEvent.click(nextTrip.getByRole('button', { name: 'Add next trip' }))
    expect(screen.getByRole('option', { name: 'Next trip' })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Yes' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Trip description' }), { target: { value: 'Visit Huế' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(onAction).toHaveBeenCalledWith({ card_id: 'list',
      command: { action: 'update', path: 'nextTrip', item_id: 'next', expected_revision: 'item-revision',
        value: expect.objectContaining({ hasTrip: true, description: 'Visit Huế' }) } }, 2)
  },
)

it('groups interests under one heading and keeps each row independently editable', () => {
  const activityPath = 'wrappingUp.activities'
  const notePath = 'wrappingUp.notes'
  const card: ManagementCard = { card_id: 'list', revision: 2, expires_at, status: 'listed', group: null,
    next_cursor: null, command: null, before: null, after: null,
    inventory: {
      items: [
        { path: activityPath, value: 'Live music', id: 'activity', revision: 'activity-revision' },
        { path: notePath, value: 'concert', id: 'note', revision: 'note-revision' },
      ],
      review_paths: [], legacy_values: {}, legacy_rows: { Interests: ['Previous travel note'] },
      revision: 'revision', path_revisions: { [activityPath]: 'activity-path', [notePath]: 'note-path' },
      paths: {
        [activityPath]: { overlay: 'Interests', choices: ['Live music'], multiple: true, other: null, text_limit: 0 },
        [notePath]: { overlay: 'Interests', choices: [], multiple: false, other: null, text_limit: 2000 },
      },
    } }
  const onAction = vi.fn()
  render(<TravelPreferencesManagementCard card={card} revision={2} disabled={false} onAction={onAction} onAnswer={vi.fn()} />)
  const interests = within(screen.getByRole('region', { name: 'Interests' }))
  expect(interests.getByRole('heading', { name: 'Interests' })).toBeTruthy()
  expect(interests.getByText('Previous travel note')).toBeTruthy()
  expect(interests.getByText('Live music')).toBeTruthy()
  expect(interests.getByText('concert')).toBeTruthy()
  fireEvent.click(interests.getByRole('button', { name: 'Edit concert' }))
  expect(interests.getByDisplayValue('concert')).toBeTruthy()
  fireEvent.click(interests.getByRole('button', { name: 'Cancel' }))
  fireEvent.click(interests.getByRole('button', { name: 'Delete Live music' }))
  expect(onAction).toHaveBeenCalledWith({ card_id: 'list',
    command: { action: 'delete', path: activityPath, item_id: 'activity', expected_revision: 'activity-revision' } }, 2)
})

it('selects a subset and prevents two lodging alternatives', () => {
  const card: SuggestionCard = { offer_id: 'offer', revision: 2, expires_at, status: 'pending', trip_id: 'trip', workflow_id: 'workflow', episode_id: 'episode',
    items: [{ option_id: 'food', label: 'Coffee shops', group: 'foodPreferences', target_scope: 'food' },
      { option_id: 'budget', label: 'Budget-friendly hotels', group: 'accommodation', target_scope: 'lodging' },
      { option_id: 'resort', label: 'Resorts', group: 'accommodation', target_scope: 'lodging' }] }
  const onAnswer = vi.fn()
  render(<TripPreferenceSuggestionCard card={card} revision={2} disabled={false} onAnswer={onAnswer} />)
  fireEvent.click(screen.getByLabelText('Coffee shops'))
  fireEvent.click(screen.getByLabelText('Budget-friendly hotels'))
  fireEvent.click(screen.getByLabelText('Resorts'))
  fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
  expect(onAnswer).toHaveBeenCalledWith({ offer_id: 'offer', decision: 'apply', option_ids: ['food', 'resort'] }, 2)
  fireEvent.click(screen.getByRole('button', { name: 'Skip' }))
  expect(onAnswer).toHaveBeenLastCalledWith({ offer_id: 'offer', decision: 'skip', option_ids: [] }, 2)
})

it('nextTrip has an independent confirmation and stops offering on a stale revision', () => {
  const card: NextTripOffer = { offer_id: 'next', revision: 2, expires_at, status: 'pending', destinations: ['Huế'],
    description: '', start_date: null, end_date: null, duration_days: 3, months: [], adults: 2, children: 0, infants: null, pets: null }
  const onAnswer = vi.fn()
  const { rerender } = render(<NextTripOfferCard card={card} revision={2} disabled={false} onAnswer={onAnswer} />)
  fireEvent.click(screen.getByRole('button', { name: 'Continue with this trip' }))
  expect(onAnswer).toHaveBeenCalledWith({ offer_id: 'next', decision: 'continue' }, 2)
  rerender(<NextTripOfferCard card={card} revision={3} disabled={false} onAnswer={onAnswer} />)
  expect(screen.queryByRole('button')).toBeNull()
})
