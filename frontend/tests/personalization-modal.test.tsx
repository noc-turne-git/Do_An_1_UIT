import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { PersonalizationModal } from '../src/features/auth/components/PersonalizationModal'

const { state } = vi.hoisted(() => {
  const path = 'wrappingUp.activities'
  return { state: {
    user: null,
    preferences: {},
    refreshProfile: vi.fn().mockResolvedValue(undefined),
    editTravelPreference: vi.fn().mockResolvedValue(undefined),
    travelPreferences: {
      items: [{ id: 'item', path, value: 'Live music', revision: 'item-revision' }],
      paths: { [path]: { overlay: 'Interests', choices: ['Live music', 'Shopping'], multiple: true, other: null, text_limit: 0 } },
      review_paths: [],
      legacy_values: {},
      revision: 'inventory-revision',
      path_revisions: { [path]: 'path-revision' },
    },
  } }
})

vi.mock('../src/features/auth/store/useAuthStore', () => ({
  useAuthStore: Object.assign((selector: (profile: typeof state) => unknown) => selector(state), { getState: () => state }),
}))

afterEach(cleanup)

it('shows one delete action per saved row and only form actions while editing', async () => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close = function () { this.removeAttribute('open') }
  render(<PersonalizationModal onClose={vi.fn()} />)
  expect(screen.queryByText(/^\?+$/)).toBeNull()
  expect(screen.getAllByRole('button', { name: 'Delete memory: Live music' })).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: 'Edit memory: Live music' }))
  expect(screen.queryByRole('button', { name: 'Edit memory: Live music' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Delete memory: Live music' })).toBeNull()
  expect(screen.getByRole('button', { name: 'Cancel' })).toBeTruthy()
  fireEvent.change(screen.getByRole('combobox', { name: 'Preference value' }), { target: { value: 'Shopping' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Save' })).toBeNull())
  expect(state.editTravelPreference).toHaveBeenNthCalledWith(1, {
    action: 'update', path: 'wrappingUp.activities', item_id: 'item', expected_revision: 'item-revision', value: 'Shopping',
  }, 'path-revision')
  fireEvent.click(screen.getByRole('button', { name: 'Delete memory: Live music' }))
  await waitFor(() => expect((screen.getByRole('button', { name: 'Delete memory: Live music' }) as HTMLButtonElement).disabled).toBe(false))
  expect(state.editTravelPreference).toHaveBeenNthCalledWith(2, {
    action: 'delete', path: 'wrappingUp.activities', item_id: 'item', expected_revision: 'item-revision',
  }, 'inventory-revision')
})
