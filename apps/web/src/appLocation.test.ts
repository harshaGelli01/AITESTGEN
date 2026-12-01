import { describe, expect, it } from 'vitest'
import { applicationTabPath, functionalViewPath, parseAppLocation } from './appLocation'

describe('parseAppLocation', () => {
  it('keeps each module in its own URL space', () => {
    expect(parseAppLocation('/modules')).toEqual({ module: 'picker' })
    expect(parseAppLocation('/accessibility/issues')).toEqual({ module: 'accessibility' })
    expect(parseAppLocation('/overview')).toEqual({ module: 'functional', view: 'overview' })
    expect(parseAppLocation('/applications')).toEqual({ module: 'functional', view: 'home' })
    expect(parseAppLocation('/applications/new')).toEqual({ module: 'functional', view: 'connect-app' })
    expect(parseAppLocation('/team/')).toEqual({ module: 'functional', view: 'team' })
  })

  it('reads an application page, defaulting to its Overview tab', () => {
    expect(parseAppLocation('/applications/abc-123/runs')).toEqual({ module: 'functional', applicationId: 'abc-123', tab: 'runs' })
    expect(parseAppLocation('/applications/abc-123')).toEqual({ module: 'functional', applicationId: 'abc-123', tab: 'overview' })
  })

  it('leaves public pages, deep links and unknown paths alone', () => {
    for (const path of ['/', '/signin', '/product', '/applications/a/test-runs/r', '/applications/a/test-runs/r/report', '/applications/a/nope', '/nowhere']) {
      expect(parseAppLocation(path)).toBeNull()
    }
  })

  it('round-trips the paths it builds', () => {
    expect(parseAppLocation(functionalViewPath('activity'))).toEqual({ module: 'functional', view: 'activity' })
    expect(parseAppLocation(applicationTabPath('abc', 'suite'))).toEqual({ module: 'functional', applicationId: 'abc', tab: 'suite' })
  })
})
