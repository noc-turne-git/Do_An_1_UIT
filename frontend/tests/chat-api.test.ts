import { afterEach, beforeEach, expect, it, vi } from 'vitest'
const mocks = vi.hoisted(() => ({ getSession: vi.fn() }))
vi.mock('../src/lib/supabase', () => ({ supabase: { auth: mocks } }))
import { chatApi } from '../src/features/chat/services/chatApi'

beforeEach(() => {
  mocks.getSession.mockResolvedValue({ data: { session: { access_token: 'test-token' } }, error: null })
  vi.stubGlobal('fetch', vi.fn())
  localStorage.clear()
})
afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs() })

it.each(['true', 'false'])('respects the local chat deadline toggle %s', async (disabled) => {
  vi.stubEnv('VITE_DISABLE_EXECUTION_TIMEOUTS', disabled)
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({ message_id: 'm1' })))
  await chatApi.send('Tiếp tục', 't1', { input_id: 'input-1' })
  const signal = vi.mocked(fetch).mock.calls[0][1]?.signal
  if (disabled === 'true') expect(signal).toBeUndefined()
  else expect(signal).toBeInstanceOf(AbortSignal)
})

it('sends authenticated text and uses the existing conversation for subsequent messages', async () => {
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({ message_id: 'm1', conversation_id: 't1' })))
  await chatApi.send('Đi Đà Lạt', 't1', { input_id: 'input-1' })
  expect(fetch).toHaveBeenCalledWith('/api/v1/chat/messages', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ content: 'Đi Đà Lạt', conversation_id: 't1', input_id: 'input-1' }),
    headers: { Authorization: 'Bearer test-token', 'Content-Type': 'application/json' },
  }))
})

it('sends an issued destination option before a workflow exists', async () => {
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({ message_id: 'accepted' })))
  const refs = {
    input_id: 'input-1', episode_id: 'episode-1', question_id: 'question-1',
    expected_revision: 2, destination_option_id: 'da_lat',
  }
  await chatApi.send('Đà Lạt', 'chat-1', refs)
  expect(JSON.parse(vi.mocked(fetch).mock.calls[0][1]!.body as string)).toEqual({
    content: 'Đà Lạt', conversation_id: 'chat-1', ...refs,
  })
})

it('reads stages for the active turn and stops polling after chat returns', async () => {
  vi.useFakeTimers()
  try {
    let finishTurn!: (response: Response) => void
    const pendingTurn = new Promise<Response>((resolve) => { finishTurn = resolve })
    const tripRequest = { budget: { amount: 7_000_000, currency: 'VND', scope: 'whole_trip' } }
    vi.mocked(fetch).mockReturnValueOnce(pendingTurn)
      .mockResolvedValueOnce(new Response(JSON.stringify({ stage: 'finding_places', trip_request: tripRequest })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ stage: 'estimating_budget' })))
    const onProgress = vi.fn()
    const turn = chatApi.send('Đi Đà Lạt', 't1', { input_id: 'input-1' }, onProgress)

    await vi.advanceTimersByTimeAsync(2_000)
    expect(onProgress.mock.calls).toEqual([
      [{ stage: 'finding_places', trip_request: tripRequest }],
      [{ stage: 'estimating_budget' }],
    ])
    const progressId = new Headers(vi.mocked(fetch).mock.calls[0][1]?.headers).get('X-Chat-Progress-ID')
    expect(progressId).toBeTruthy()
    expect(fetch).toHaveBeenNthCalledWith(2, '/api/v1/chat/progress', expect.objectContaining({
      headers: { Authorization: 'Bearer test-token', 'X-Chat-Progress-ID': progressId },
    }))
    finishTurn(new Response(JSON.stringify({ message_id: 'accepted' })))
    await expect(turn).resolves.toMatchObject({ message_id: 'accepted' })
    await vi.advanceTimersByTimeAsync(5_000)
    expect(fetch).toHaveBeenCalledTimes(3)
  } finally {
    vi.useRealTimers()
  }
})

it('creates and reuses an anonymous session when signed out', async () => {
  mocks.getSession.mockResolvedValue({ data: { session: null }, error: null })
  vi.mocked(fetch)
    .mockResolvedValueOnce(new Response(JSON.stringify({ anonymous_session_id: 'guest-1' }), { status: 201 }))
    .mockResolvedValueOnce(new Response(JSON.stringify({ message_id: 'm1', conversation_id: 't1' })))
    .mockResolvedValueOnce(new Response('[]'))
  await chatApi.send('Hello')
  await chatApi.history('t1')
  expect(fetch).toHaveBeenNthCalledWith(1, '/api/v1/chat/anonymous-sessions', expect.objectContaining({ method: 'POST' }))
  expect(fetch).toHaveBeenNthCalledWith(2, '/api/v1/chat/messages', expect.objectContaining({
    headers: expect.objectContaining({ 'X-Anonymous-Session-ID': 'guest-1' }),
  }))
  expect(fetch).toHaveBeenNthCalledWith(3, '/api/v1/chat/conversations/t1/messages', expect.objectContaining({
    headers: expect.objectContaining({ 'X-Anonymous-Session-ID': 'guest-1' }),
  }))
})

it('loads history and surfaces API failures without reporting success', async () => {
  vi.mocked(fetch).mockResolvedValueOnce(new Response('[]'))
  expect(await chatApi.history('t1')).toEqual([])
  const log = vi.spyOn(console, 'error').mockImplementation(() => {})
  try {
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ error: { message: 'Trip not found' } }), { status: 404 }))
    await expect(chatApi.send('Hello', 't1')).rejects.toThrow('Trip not found')
  } finally {
    log.mockRestore()
  }
})

it('reloads planning checkpoints and submits a typed answer with both revisions', async () => {
  vi.mocked(fetch)
    .mockResolvedValueOnce(new Response(JSON.stringify({ workflow_id: 'workflow-1', revision: 8 })))
    .mockResolvedValueOnce(new Response(JSON.stringify({ message_id: 'accepted' })))
  expect(await chatApi.checkpoint('trip/1')).toMatchObject({ workflow_id: 'workflow-1', revision: 8 })
  const answer = {
    question_id: 'question-1', expected_input_revision: 3, option_id: 'decline', action: { kind: 'decline' } as const,
  }
  await chatApi.send('Giữ nguyên', 'trip/1', {
    input_id: 'input-1', workflow_id: 'workflow-1', episode_id: 'episode-1', question_id: 'question-1',
    expected_revision: 8, expected_transitions: 11, expected_input_revision: 3, planning_answer: answer,
  })
  expect(fetch).toHaveBeenNthCalledWith(1, '/api/v1/chat/conversations/trip%2F1/checkpoint', expect.any(Object))
  expect(JSON.parse(vi.mocked(fetch).mock.calls[1][1]!.body as string)).toMatchObject({
    input_id: 'input-1', workflow_id: 'workflow-1', episode_id: 'episode-1', question_id: 'question-1',
    expected_revision: 8, expected_transitions: 11, expected_input_revision: 3, planning_answer: answer,
  })
})
