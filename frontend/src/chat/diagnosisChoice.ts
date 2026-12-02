import type { UUID } from '../api/types'

export const symptoms = ['Не включается', 'Ложные тревоги', 'Не считает проходы', 'Сигнал не прекращается'] as const
export type DiagnosisChoice = {
  problem: (typeof symptoms)[number] | 'published'
  model: UUID | null
}
