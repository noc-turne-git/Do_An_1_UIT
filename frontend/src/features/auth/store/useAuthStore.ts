import { create } from 'zustand'
import type { PreferenceInventory, PreferenceCommand, PreferenceValue } from '../../preferences/travelPreferences'
import { apiRequest } from '../../../services/api/client'
import type { Session } from '@supabase/supabase-js'
import { requireGoogleProvider, requireSupabase, supabase } from '../../../lib/supabase'

type User = { id: string; role: 'traveler'; email: string; firstName: string; lastName: string; avatarUrl?: string }
type Preferences = Record<string, unknown>
type ProfileResponse = { preferences: Preferences; first_name: string | null; last_name: string | null; travel_preferences: PreferenceInventory }
function cleanPreferences(raw: Preferences) {
  const preferences = { ...raw }
  delete preferences.firstName
  delete preferences.lastName
  delete preferences.email
  delete preferences._travel_preferences
  return preferences
}
type AuthState = {
  user: User | null
  preferences: Preferences
  travelPreferences: PreferenceInventory | null
  refreshProfile: () => Promise<void>
  editTravelPreference: (command: PreferenceCommand, revision: string) => Promise<void>
  resolvePreferenceOverlay: (group: string, selected: Record<string, PreferenceValue[]>, revision: string) => Promise<void>
  ready: boolean
  profileError: string
  recovery: boolean
  login: (email: string, password: string) => Promise<void>
  loginWithGoogle: (returnTo?: string) => Promise<void>
  register: (email: string, password: string) => Promise<boolean>
  resetPassword: (email: string) => Promise<void>
  savePreferences: (preferences: Preferences, expectedRevision?: string) => Promise<void>
  logout: () => Promise<void>
}
function sessionUser(session: Session): User {
  const metadata = session.user.user_metadata ?? {}
  const text = (value: unknown) => typeof value === 'string' ? value.trim() : ''
  const firstName = text(metadata.given_name) || text(metadata.first_name)
  const lastName = text(metadata.family_name) || text(metadata.last_name)
  const fullName = text(metadata.full_name) || text(metadata.name)
  const avatarUrl = text(metadata.avatar_url) || text(metadata.picture)
  return { id: session.user.id, email: session.user.email ?? '', role: 'traveler',
    firstName: firstName || (lastName ? '' : fullName), lastName, avatarUrl }
}
export const useAuthStore = create<AuthState>((set, get) => ({
  user: null, preferences: {}, travelPreferences: null, ready: !supabase, profileError: '', recovery: false,
  loginWithGoogle: async (returnTo) => {
    await requireGoogleProvider()
    sessionStorage.removeItem('travelio.authReturnTo')
    if (returnTo) sessionStorage.setItem('travelio.authReturnTo', returnTo)
    const { error } = await requireSupabase().auth.signInWithOAuth({
      provider: 'google',
      options: {
        redirectTo: window.location.origin + '/auth/callback',
        queryParams: { prompt: 'select_account' },
      },
    })
    if (error) {
      sessionStorage.removeItem('travelio.authReturnTo')
      throw error
    }
  },
  login: async (email, password) => {
    const { data, error } = await requireSupabase().auth.signInWithPassword({ email: email.trim().toLowerCase(), password })
    if (error) throw error
    await loadProfile(data.session)
  },
  register: async (email, password) => {
    const { data, error } = await requireSupabase().auth.signUp({ email: email.trim().toLowerCase(), password,
      options: { emailRedirectTo: window.location.origin + '/home' } })
    if (error) throw error
    if (data.session) await loadProfile(data.session)
    return Boolean(data.session)
  },
  resetPassword: async (email) => {
    const { error } = await requireSupabase().auth.resetPasswordForEmail(email.trim().toLowerCase(), { redirectTo: window.location.origin + '/reset-password' })
    if (error) throw error
  },
  refreshProfile: async () => {
    const { data, error } = await requireSupabase().auth.getSession()
    if (error) throw error
    await loadProfile(data.session)
  },
  editTravelPreference: async (command, revision) => {
    await changeTravelPreferences('/api/v1/profile/travel-preferences', { command, inventory_revision: revision })
  },
  resolvePreferenceOverlay: async (group, selected, revision) => {
    await changeTravelPreferences('/api/v1/profile/travel-preferences/resolve-overlay', { group, selected, expected_revision: revision })
  },
  savePreferences: async (changes, expectedRevision) => {
    const user = get().user
    if (!user) throw new Error('Vui lòng đăng nhập trước khi lưu sở thích.')
    const { data, error } = await requireSupabase().auth.getSession()
    if (error) throw error
    if (data.session?.user.id !== user.id) throw new Error('Vui lòng đăng nhập lại.')
    const { firstName, lastName, ...preferences_patch } = changes
    delete preferences_patch.email
    const names = {
      ...(typeof firstName === 'string' ? { first_name: firstName.trim() || null } : {}),
      ...(typeof lastName === 'string' ? { last_name: lastName.trim() || null } : {}),
    }
    if (!Object.keys(preferences_patch).length && !Object.keys(names).length) return
    let saved: ProfileResponse
    try {
      saved = await apiRequest('/api/v1/profile', {
        method: 'PATCH', headers: { Authorization: 'Bearer ' + data.session.access_token },
        body: JSON.stringify({ ...names, ...(Object.keys(preferences_patch).length ? { preferences_patch, expected_preferences_revision: expectedRevision ?? get().travelPreferences?.revision } : {}) }),
      })
    } catch (cause) {
      throw new Error(cause instanceof Error || (cause && typeof cause === 'object' && 'message' in cause)
        ? String(cause.message) : 'Không thể lưu hồ sơ.', { cause })
    }
    const savedPreferences: Preferences = { ...saved.preferences }
    delete savedPreferences.firstName
    delete savedPreferences.lastName
    delete savedPreferences.email
    if (get().user?.id === user.id) set({ preferences: savedPreferences, travelPreferences: saved.travel_preferences ?? null, user: { ...user, firstName: saved.first_name ?? (typeof firstName === 'string' ? '' : user.firstName), lastName: saved.last_name ?? (typeof lastName === 'string' ? '' : user.lastName) }, profileError: '' })
  },
  logout: async () => {
    const { error } = await requireSupabase().auth.signOut()
    if (error) throw error
    set({ user: null, preferences: {}, travelPreferences: null, recovery: false, profileError: '' })
  },
}))
let profileRequest = 0
async function loadProfile(session: Session | null) {
  const request = ++profileRequest
  if (!session) {
    useAuthStore.setState({ user: null, preferences: {}, travelPreferences: null, ready: true, recovery: false, profileError: '' })
    return
  }
  if (useAuthStore.getState().user?.id !== session.user.id) useAuthStore.setState({ user: sessionUser(session), preferences: {}, travelPreferences: null, ready: false })
  let data: ProfileResponse | undefined
  let error = false
  try { data = await apiRequest<ProfileResponse>('/api/v1/profile', { headers: { Authorization: 'Bearer ' + session.access_token } }) } catch { error = true }
  if (!data) {
    // Keep authentication and existing profile settings available during an API outage.
    // Typed preference changes still need the server-projected inventory.
    const fallback = await requireSupabase().from('profiles').select('preferences, first_name, last_name').eq('id', session.user.id).single()
    if (fallback.data) data = { ...fallback.data, travel_preferences: null } as unknown as ProfileResponse
    error = Boolean(fallback.error)
  }
  if (request !== profileRequest || useAuthStore.getState().user?.id !== session.user.id) return
  const preferences = cleanPreferences(data?.preferences ?? {})
  const user = sessionUser(session)
  // Saved profile names take priority; older Google profiles may have empty name columns.
  const hasSavedName = Boolean(data?.first_name?.trim() || data?.last_name?.trim())
  useAuthStore.setState({
    user: hasSavedName ? { ...user, firstName: data?.first_name ?? '', lastName: data?.last_name ?? '' } : user,
    preferences, travelPreferences: data?.travel_preferences ?? null, ready: true, profileError: error ? 'Could not load your profile. Please sign in again to retry.' : '',
  })
}
async function changeTravelPreferences(path: string, body: unknown) {
  const userId = useAuthStore.getState().user?.id
  const { data, error } = await requireSupabase().auth.getSession()
  if (error) throw error
  if (!userId || data.session?.user.id !== userId) throw new Error('Please sign in again.')
  const saved = await apiRequest<ProfileResponse>(path, { method: 'POST', headers: { Authorization: 'Bearer ' + data.session.access_token }, body: JSON.stringify(body) })
  if (useAuthStore.getState().user?.id === userId) useAuthStore.setState({ preferences: cleanPreferences(saved.preferences), travelPreferences: saved.travel_preferences ?? null })
}
export function initializeAuth() {
  localStorage.removeItem('travel-mock-auth')
  localStorage.removeItem('travel-profile-draft')
  if (!supabase) return () => {}
  const { data: { subscription } } = supabase.auth.onAuthStateChange((event, session) => {
    if (event === 'PASSWORD_RECOVERY' && window.location.pathname === '/reset-password') useAuthStore.setState({ recovery: true })
    // Database calls run outside the auth callback lock.
    setTimeout(() => { void loadProfile(session) }, 0)
  })
  return () => subscription.unsubscribe()
}
