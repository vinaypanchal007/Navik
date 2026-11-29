import type { ModelOption } from '../types/index.ts'

export const MODELS: ModelOption[] = [
  {
    id: 'auto',
    label: 'Navik Auto',
    detail: 'Balances speed and depth',
  },
  {
    id: 'fast',
    label: 'Navik Fast',
    detail: 'Shorter turns and quicker edits',
  },
  {
    id: 'reasoning',
    label: 'Navik Reasoning',
    detail: 'Spends longer on the plan',
  },
]
