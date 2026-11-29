import { createContext } from 'react'

export type ReaderProject = { paperId: string; projectId: string }
export const ReaderProjectContext = createContext<(value: ReaderProject | null) => void>(() => {})
