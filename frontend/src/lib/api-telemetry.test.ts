import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const track = vi.fn()
vi.mock('./report', () => ({ track, report: vi.fn(), identifyTelemetry: vi.fn() }))

const { apiRoute, clearMeToken, publicFetch } = await import('./api')

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const fetchMock = vi.fn<typeof fetch>()

beforeEach(() => {
  track.mockReset()
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  clearMeToken()
  window.Telegram = { WebApp: { initData: 'signed' } }
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('apiRoute', () => {
  it('keeps the route and drops ids, tokens and the query', () => {
    expect(apiRoute('/api/v1/public/listings/123/?q=0912345678&city=toronto')).toBe('/api/v1/public/listings/:id/')
    expect(apiRoute('/api/v1/home/outreach/landing/a1b2c3d4e5f60718/')).toBe('/api/v1/home/outreach/landing/:token/')
    expect(apiRoute('/api/v1/me/alerts/')).toBe('/api/v1/me/alerts/')
  })
})

describe('api_request_failed', () => {
  it('reports a failed request with route, method and status only', async () => {
    fetchMock.mockResolvedValue(json({ code: 'listing_closed', detail: 'secret text' }, 409))
    await publicFetch('/api/v1/public/listings/7/?q=secret')
    expect(track).toHaveBeenCalledWith('api_request_failed', { path: '/api/v1/public/listings/:id/', method: 'GET', status: 409, code: 'listing_closed' })
    expect(JSON.stringify(track.mock.calls)).not.toContain('secret')
  })

  it('reports a network failure with status 0', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'))
    await publicFetch('/api/v1/public/cities/')
    expect(track).toHaveBeenCalledWith('api_request_failed', expect.objectContaining({ path: '/api/v1/public/cities/', status: 0 }))
  })

  it('says nothing for a success or an abort', async () => {
    fetchMock.mockResolvedValue(json({ id: 1 }))
    await publicFetch('/api/v1/public/listings/1/')
    const controller = new AbortController()
    controller.abort()
    fetchMock.mockRejectedValue(new DOMException('aborted', 'AbortError'))
    await publicFetch('/api/v1/public/listings/1/', { signal: controller.signal })
    expect(track).not.toHaveBeenCalledWith('api_request_failed', expect.anything())
  })
})
