import { useCallback, useState, type ReactNode } from 'react'
import { chatModels, chatScenarios, type ChatInput } from '../api/httpChat'
import type { UUID } from '../api/types'
import { useResource } from '../state/useResource'
import type { DiagnosisChoice } from './diagnosisChoice'

function Scenarios({
  model,
  disabled,
  onStart,
}: {
  model: UUID
  disabled: boolean
  onStart: (input: ChatInput) => void
}) {
  const [attempt, setAttempt] = useState(0)
  const load = useCallback(
    (signal: AbortSignal) => chatScenarios(model, signal),
    [model, attempt],
  )
  const scenarios = useResource(load)
  return (
    <div aria-label="Опубликованные сценарии">
      {scenarios.status === 'loading' && (
        <p role="status">Загружаем сценарии…</p>
      )}
      {scenarios.status === 'error' && (
        <p role="alert">
          Не удалось загрузить сценарии.{' '}
          <button onClick={() => setAttempt((n) => n + 1)} disabled={disabled}>
            Повторить загрузку сценариев
          </button>
        </p>
      )}
      {scenarios.status === 'success' &&
        (scenarios.data.items.length ? (
          <div className="wz-opts">
            {scenarios.data.items.map((s) => (
              <button
                className="wz-o"
                disabled={disabled}
                key={s.key}
                onClick={() =>
                  onStart({
                    type: 'start_diagnosis',
                    model_id: s.model_id,
                    tree_key: s.key,
                  })
                }
              >
                {s.title}
              </button>
            ))}
          </div>
        ) : (
          <p>
            Для этой модели нет доступных опубликованных сценариев. Можно
            выбрать другую модель или обратиться к специалисту.
          </p>
        ))}
      <button
        className="text-button"
        disabled={disabled}
        onClick={() => setAttempt((n) => n + 1)}
      >
        Обновить сценарии
      </button>
    </div>
  )
}
export function DiagnosisMenu({
  disabled,
  onStart,
  choice,
  onChoose,
  specialist,
}: {
  choice: DiagnosisChoice
  disabled: boolean
  onStart: (input: ChatInput) => void
  onChoose: (choice: DiagnosisChoice) => void
  specialist: ReactNode
}) {
  const { model, problem } = choice
  const setModel = (model: UUID | null) => onChoose({ problem, model })
  const symptom = problem === 'published' ? null : problem
  const [attempt, setAttempt] = useState(0)
  const load = useCallback(chatModels, [attempt])
  const models = useResource(load)
  // The public scenario DTO has key/title/model only, no reviewed symptom
  // relation. Never infer that relation from a key or a similar-looking title.
  return (
    <section className="chat-panel" aria-label="Начало диагностики">
      <h3 className="wz-q">{model ? (symptom ? `Неисправность: ${symptom}` : 'Выберите опубликованный сценарий') : 'Какая модификация у изделия?'}</h3>
      {symptom && !model && <p className="wz-lead">Неисправность: {symptom}.</p>}
      {model ? <nav className="wz-path" aria-label="Сделанный выбор">Модификация <button type="button" disabled={disabled} onClick={() => setModel(null)} aria-label="Изменить модификацию">{models.data?.find(m => m.id === model)?.name}</button></nav> : <div className="wz-opts" aria-label="Модель для диагностики">
        {models.data?.map(m => <button className="wz-o" key={m.id} type="button" disabled={disabled} onClick={() => setModel(m.id)}>{m.name}</button>)}
        <button className="wz-o" type="button" disabled={disabled} onClick={() => onStart({type:'text',value:'Не знаю модификацию изделия'})}>Не знаю</button>
      </div>}
      {models.status === 'loading' && <p role="status">Загружаем модели…</p>}
      {models.status === 'error' && (
        <p role="alert">
          Не удалось загрузить модели.{' '}
          <button disabled={disabled} onClick={() => setAttempt((n) => n + 1)}>
            Повторить загрузку моделей
          </button>
        </p>
      )}
      {models.status === 'success' && !models.data.length && (
        <p>Модели оборудования пока не опубликованы.</p>
      )}
      {model && symptom && <>
        <p role="status">Для этой неисправности нет подтверждённого соответствия опубликованному сценарию. Диагностика не запущена.</p>
        <a className="doc" href="#docs">Открыть документацию</a>
        <button className="wz-o" type="button" disabled={disabled} onClick={() => onChoose({ problem: 'published', model })}>Выбрать опубликованный сценарий</button>
      </>}
      {model && !symptom && (
        <Scenarios
          key={model}
          model={model}
          disabled={disabled}
          onStart={onStart}
        />
      )}
      {specialist}
    </section>
  )
}
