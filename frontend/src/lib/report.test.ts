import { describe, expect, it, vi } from 'vitest'
import { holdEarlyErrors, releaseEarlyErrors, type Sink } from './report'

const sink = (): Sink & { exception: ReturnType<typeof vi.fn> } => ({ event: vi.fn(), context: vi.fn(), identify: vi.fn(), exception: vi.fn() })

describe('early errors', () => {
  it('holds a crash from before PostHog loads and hands it over with its stack', () => {
    holdEarlyErrors()
    const error = new Error('boom at boot')
    window.dispatchEvent(new ErrorEvent('error', { error, message: error.message }))
    const target = sink()
    releaseEarlyErrors(target)
    expect(target.exception).toHaveBeenCalledWith(error)
  })

  it('stops holding once released', () => {
    holdEarlyErrors()
    const target = sink()
    releaseEarlyErrors(target)
    const quiet = (event: ErrorEvent) => event.preventDefault()
    window.addEventListener('error', quiet)
    window.dispatchEvent(new ErrorEvent('error', { error: new Error('later'), message: 'later', cancelable: true }))
    window.removeEventListener('error', quiet)
    releaseEarlyErrors(target)
    expect(target.exception).not.toHaveBeenCalled()
  })
})
