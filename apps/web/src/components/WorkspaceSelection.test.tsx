import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { UserRead } from '../api'
import { WorkspaceSelection } from './WorkspaceSelection'

const USER = { name: 'Ada Lovelace', email: 'ada@example.com', role: 'admin' } as UserRead

describe('WorkspaceSelection', () => {
  it('offers both modules and reports which one was picked', () => {
    const onSelect = vi.fn()
    render(<WorkspaceSelection user={USER} onSelect={onSelect} />)
    expect(screen.getByRole('heading', { name: 'What would you like to test?' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /^Explore Functional Testing/ }))
    expect(onSelect).toHaveBeenLastCalledWith('functional')

    fireEvent.click(screen.getByRole('button', { name: /^Explore Accessibility Testing/ }))
    expect(onSelect).toHaveBeenLastCalledWith('accessibility')
  })
})
