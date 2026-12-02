import type { ChatReply, UUID } from '../api/types'
import { SourceLink } from './SourceLink'
import { ItemPrice, ApplicabilityStatus } from '../components/ItemFacts'
import { ItemImage } from '../components/ItemImage'
import { isSupportAction, preferredSupportAction } from './supportAction'

const status = {
  question: 'Вопрос',
  results: 'Результаты',
  no_match: 'Выберите действие или уточните запрос',
  completed: 'Диагностика завершена',
  handoff: 'Обратитесь к специалисту',
}
export function ReplyView({
  reply,
  current = false,
  step = false,
  disabled = true,
  onInput,
  onAction,
  onItem,
  onSpecialist,
}: {
  reply: ChatReply
  current?: boolean
  step?: boolean
  disabled?: boolean
  onInput?: (input: ChatReply['buttons'][number]['input']) => void
  onAction?: (action: ChatReply['actions'][number]) => void
  onItem?: (id: UUID) => void
  onSpecialist?: (action?: ChatReply['actions'][number]) => void
}) {
  const buttons = reply.buttons.filter((button) => button.input.type !== 'select_mode')
  const supportAction = current ? preferredSupportAction(reply.actions) : undefined
  const actions = reply.actions.filter(action => !isSupportAction(action))
  const specialist = onSpecialist && <button className={step ? 'wz-o' : 'secondary-button'} disabled={disabled}
    onClick={() => onSpecialist(supportAction)}>Связаться со специалистом</button>
  return (
    <article
      className={`${step ? 'wizard-step' : 'chat-reply'} ${reply.resolution}`}
      aria-label={current ? 'Актуальный ответ' : 'Ответ из истории'}
    >
      <p className={step ? "wz-q" : "eyebrow"}>{status[reply.resolution]}</p>
      <p className={step ? "wz-lead" : "chat-text"}>{reply.text}</p>
      {reply.sources.length > 0 && (
        <ul aria-label="Источники">
          {reply.sources.map((s) => (
            <li key={s.section_id}>
              <SourceLink source={s} disabled={current && disabled} />
            </li>
          ))}
        </ul>
      )}
      {reply.items.length > 0 && (
        <div className="catalog-grid">
          {reply.items.map((item) => (
            <article className="catalog-card" key={item.id}>
              <ItemImage item={item} />
              <div className="card-body">
                <p className="sku">{item.sku}</p>
                <h3>{item.name}</h3>
                <ApplicabilityStatus item={item} />
                <ItemPrice item={item} />
                <p>Редакция позиции: {item.revision}</p>
                {current && (
                  <button
                    className={step ? "wz-o" : "secondary-button"}
                    disabled={disabled}
                    onClick={() => onItem?.(item.id)}
                  >
                    Открыть карточку: {item.name}
                  </button>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
      {current && (
        <>
          {(!step || buttons.length > 0) && <div className={step ? "wz-opts" : "chat-controls"} aria-label="Текущий шаг">
            {buttons.map((b) => (
              <button
                key={b.id}
                className={step ? "wz-o" : "secondary-button"}
                disabled={disabled}
                onClick={() => onInput?.(b.input)}
              >
                {b.label}
              </button>
            ))}
          </div>}
        </>
      )}
      {((current && actions.length > 0) || specialist) && <div className={step ? "wz-opts" : "chat-controls"} aria-label="Действия ответа">
            {current && actions.map((action, index) => {
              switch (action.type) {
                case 'open_document':
                  return (
                    <SourceLink
                      key={index}
                      source={action.payload}
                      disabled={disabled}
                    />
                  )
                case 'open_item':
                  return (
                    <button
                      key={index}
                      className={step ? "wz-o" : "secondary-button"}
                      disabled={disabled}
                      onClick={() => onAction?.(action)}
                    >
                      Карточка{' '}
                      {reply.items.find((i) => i.id === action.payload.item_id)
                        ?.name ?? 'позиции'}
                    </button>
                  )
                case 'open_request_form':
                  return (
                    <button
                      key={index}
                      className={step ? "wz-o" : "secondary-button"}
                      disabled={disabled}
                      onClick={() => onAction?.(action)}
                    >
                      Проверить коммерческую заявку
                    </button>
                  )
                default:
                  return null
              }
            })}
            {specialist}
          </div>}
    </article>
  )
}
