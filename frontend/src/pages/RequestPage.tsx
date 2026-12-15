import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type FormEvent,
  type ChangeEvent,
} from 'react'
import { CatalogError, type CatalogSource } from '../api/catalog'
import type { OrdersSource } from '../api/httpOrders'
import type {
  CatalogItem,
  OrderCreate,
  OrderItemInput,
  OrderReceipt,
  UUID,
} from '../api/types'
import { formatKopecks, formatPrice, toKopecks } from '../state/money'
import { emptyForm, validateForm, type FormValues } from '../state/requestForm'
import { MAX_REQUEST_ITEMS, validQty, type Selection } from '../state/selection'
import { Submission } from '../state/submission'
import { useResource } from '../state/useResource'
import { PrivacyPolicy } from '../components/PrivacyPolicy'
import { ItemImage } from '../components/ItemImage'
import { ServicePrices } from '../components/ServicePrices'
import { DeliveryEstimate } from '../components/DeliveryEstimate'
import { ReferenceRequestForm } from '../components/ReferenceRequestForm'
import { addressError, deliveryComment } from '../state/requestAddress'
import { followPortalLink } from '../components/ReferenceFooter'
import type { QuickSupportDraft } from '../components/HomeContacts'

function CatalogChanges({
  previous,
  current,
}: {
  previous: CatalogItem | null | undefined
  current: CatalogItem
}) {
  if (!previous) return null
  const price = (item: CatalogItem) =>
    item.price === null
      ? 'Цена по запросу'
      : `${formatPrice(item.price)} RUB / ${item.unit}`
  const changes: string[] = []
  if (previous.name !== current.name)
    changes.push(`Название: ${previous.name} → ${current.name}`)
  if (previous.sku !== current.sku)
    changes.push(`SKU: ${previous.sku} → ${current.sku}`)
  if (price(previous) !== price(current))
    changes.push(`Цена: ${price(previous)} → ${price(current)}`)
  if (previous.kind !== current.kind)
    changes.push(`Тип: ${current.kind === 'product' ? 'Товар' : 'Услуга'}`)
  if (previous.requires_shipping !== current.requires_shipping)
    changes.push(
      `Доставка: ${current.requires_shipping ? 'требуется' : 'не требуется'}`,
    )
  return changes.length ? (
    <ul aria-label="Изменения позиции">
      {changes.map((change) => (
        <li key={change}>{change}</li>
      ))}
    </ul>
  ) : null
}

const ORDER_STATUS_LABELS: Record<string, string> = {
  new: 'Новая',
  in_progress: 'В работе',
  closed: 'Закрыта',
  cancelled: 'Отменена',
}

function Receipt({ receipt, isSupport }: { receipt: OrderReceipt; isSupport: boolean }) {
  const amount = (v: OrderReceipt['items_total']) =>
    v === null ? 'Уточняется' : `${formatPrice(v)} RUB`
  return (
    <section className="request-panel" aria-label="Подтверждение заявки">
      <p className="eyebrow">ЗАЯВКА ПОЛУЧЕНА</p>
      <h1>Заявка №{receipt.number}</h1>
      <dl className="request-totals">
        <dt>Начальный статус</dt>
        <dd>{ORDER_STATUS_LABELS[receipt.status] ?? receipt.status}</dd>
        {!isSupport && (
          <>
            <dt>Известная часть стоимости</dt>
            <dd>{amount(receipt.known_subtotal)}</dd>
            <dt>Стоимость всех позиций</dt>
            <dd>{amount(receipt.items_total)}</dd>
            <dt>Доставка</dt>
            <dd>
              {receipt.delivery_status === 'not_required'
                ? 'Не требуется'
                : 'Требует расчёта'}
            </dd>
            <dt>Стоимость доставки</dt>
            <dd>{amount(receipt.delivery_cost)}</dd>
            <dt>Общая сумма</dt>
            <dd>{amount(receipt.total_amount)}</dd>
            <dt>Валюта</dt>
            <dd>{receipt.currency}</dd>
          </>
        )}
      </dl>
      <p>
        {isSupport
          ? 'Обращение зарегистрировано в системе. Технический специалист свяжется с вами по указанным контактам.'
          : 'Суммы предварительные. Неизвестные цены и доставку уточнит менеджер. Подтверждение заявки не означает заключение договора, выставление счёта, оплату или гарантированную цену доставки.'}
      </p>
    </section>
  )
}
const messages = {
  chat_expired:
    'Срок вашей сессии истёк. Заявка не создана. Введённые данные сохранены в открытой форме. Можно оформить обращение независимо от чата.',
  catalog_changed:
    'Каталог изменился. Перечитываем позиции; проверьте актуальные данные и подтвердите заявку заново.',
  consent_changed:
    'Текст согласия изменился. Прочитайте актуальный текст и примите его заново.',
  validation:
    'Сервер отклонил данные заявки. Проверьте имя, контакты, длину полей и количество позиций. Введённые значения сохранены в открытой форме.',
  idempotency_conflict:
    'Не удалось безопасно сопоставить запрос. Повторная отправка с новым ключом заблокирована. Обратитесь к менеджеру для проверки предыдущей заявки.',
  not_found:
    'Не удалось получить подтверждение заявки. Обратитесь к менеджеру для проверки. Автоматическая новая отправка недоступна.',
}

export type SupportContext = {
  draft: string | null
  contactDraft?: Omit<QuickSupportDraft, 'comment'>
  owner: { session_id: UUID; session_token: string } | null
}

export function RequestPage({
  source,
  orders,
  selection,
  submission,
  active,
  onBack,
  support,
  onChat,
  onNew,
  onEmptyRequest,
  independentRequested = false,
  onIndependent,
  onKeepChat,
}: {
  source: CatalogSource
  orders: OrdersSource
  selection: Selection
  submission: Submission
  active: boolean
  onBack: () => void
  support?: SupportContext
  onChat?: () => void
  onNew?: () => void
  onEmptyRequest?: (draft: QuickSupportDraft) => void
  independentRequested?: boolean
  onIndependent?: () => void
  onKeepChat?: () => void
}) {
  const state = useSyncExternalStore(submission.subscribe, submission.snapshot)
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (state.kind !== 'rate_limited') return
    setNow(Date.now())
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [state])
  const anchor = useRef<HTMLElement>(null)
  const [values, setValues] = useState<FormValues>(() => ({
    ...emptyForm,
    ...support?.contactDraft,
    comment: support?.draft ?? '',
  }))
  const [siteFallback, setSiteFallback] = useState(false)
  const owner = siteFallback ? null : support?.owner
  const isSupport = support !== undefined
  useLayoutEffect(() => {
    setSiteFallback(false)
    setAccepted(false)
    setConfirmed(false)
  }, [support?.owner?.session_id])
  const [accepted, setAccepted] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [touched, setTouched] = useState(false)
  const [formChecked, setFormChecked] = useState(false)
  const [address, setAddress] = useState('')
  const [showReview, setShowReview] = useState(false)
  const review = useRef<HTMLDialogElement>(null)
  const reviewVisible = showReview && active && state.kind !== 'success'
  useEffect(() => {
    const dialog = review.current
    if (!dialog || !reviewVisible) return
    dialog.showModal()
    return () => dialog.close()
  }, [reviewVisible])
  const closeReview = () => {
    setShowReview(false)
    setConfirmed(false)
    setAccepted(false)
    setTouched(false)
  }
  const setField = <K extends keyof FormValues,>(field: K, value: FormValues[K]) => {
    setValues((current) => ({ ...current, [field]: value }))
    setConfirmed(false)
  }
  useEffect(() => {
    if (!active) return
    anchor.current?.focus({ preventScroll: true })
    if (window.scrollY > 0) window.scrollTo({ top: 0, behavior: 'instant' })
  }, [active, state.kind === 'success'])
  const idsKey = selection.items.map((row) => row.item_id).join(',')
  const load = useCallback(
    async (signal: AbortSignal) => {
      if (!active || isSupport) return []
      return Promise.all(
        selection.items.map(async (row) => {
          try {
            return {
              id: row.item_id,
              item: await source.getItem(row.item_id, null, signal),
            }
          } catch (error) {
            if (error instanceof CatalogError && error.status === 404)
              return { id: row.item_id, item: null }
            throw error
          }
        }),
      )
    },
    [source, idsKey, attempt, active, isSupport],
  )
  const details = useResource(load)
  const previousReview = useRef<typeof details.data>(null)
  const consent = useResource(
    useCallback(
      (signal: AbortSignal) => orders.getConsent(signal),
      [orders, attempt, active],
    ),
  )
  const policy = useResource(
    useCallback(
      (signal: AbortSignal) => orders.getPolicy(signal),
      [orders, attempt, active],
    ),
  )
  const documentsReady =
    consent.status === 'success' &&
    policy.status === 'success' &&
    policy.data.collection_enabled &&
    policy.data.consent_version === consent.data.version
  useLayoutEffect(() => {
    setAccepted(false)
    setConfirmed(false)
  }, [
    active,
    attempt,
    consent.data?.version,
    consent.data?.checksum,
    policy.data?.version,
    policy.data?.checksum,
  ])
  // Conflict responses prove rejection of this logical request. Refresh while
  // retaining the rejected marker until the user explicitly starts a review.
  useEffect(() => {
    if (
      state.kind === 'rejected' &&
      (state.reason === 'catalog_changed' || state.reason === 'consent_changed')
    )
      setAttempt((n) => n + 1)
  }, [state])
  useEffect(() => {
    if (!['sending', 'uncertain', 'recovered', 'rate_limited'].includes(state.kind)) return
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [state.kind])
  const editing = state.kind === 'editing'
  let subtotal = 0n
  let unknown = 0
  let shipping = false
  let hasProducts = false
  let hasServices = false
  let needsReview = false
  let unavailable = false
  for (const row of isSupport ? [] : selection.items) {
    const detail = details.data?.find((v) => v.id === row.item_id)
    const item = detail?.item
    if (!item) unavailable = true
    if (item && item.revision !== row.revision) needsReview = true
    if (item?.kind === 'product') hasProducts = true
    if (item?.kind === 'service') hasServices = true
    if (item?.price_mode === 'fixed' && item.price !== null)
      subtotal += toKopecks(item.price) * BigInt(row.qty)
    else unknown++
    shipping ||= item?.requires_shipping ?? false
  }
  const subtotalLabel =
    hasServices && !hasProducts
      ? 'Итого за услуги:'
      : hasServices && hasProducts
        ? 'Итого за позиции:'
        : 'Итого за детали:'
  const comment = deliveryComment(values.comment, address, shipping)
  const addressProblem = shipping ? addressError(address) : undefined
  const errors = validateForm(
    { ...values, comment, city: shipping ? values.city : '' },
    isSupport,
  )
  const validSelection =
    selection.items.length >= 1 &&
    selection.items.length <= MAX_REQUEST_ITEMS &&
    new Set(selection.items.map((row) => row.item_id)).size ===
      selection.items.length &&
    selection.items.every((row) => validQty(row.qty))
  const ready =
    editing &&
    !(independentRequested && owner) &&
    source.mode === 'api' &&
    (isSupport || validSelection) &&
    details.status === 'success' &&
    !unavailable &&
    !needsReview &&
    documentsReady
  const submit = (event: FormEvent) => {
    event.preventDefault()
    setTouched(true)
    if (
      !ready ||
      !accepted ||
      !confirmed ||
      Object.keys(errors).length ||
      addressProblem ||
      !consent.data
    )
      return
    const items = selection.items.map(({ item_id, qty, revision }) => ({
      item_id,
      qty,
      expected_revision: revision,
    })) as [OrderItemInput, ...OrderItemInput[]]
    const body: OrderCreate = {
      ...(isSupport
        ? { kind: 'support' as const, items: [] as [], comment: values.comment }
        : { kind: 'commercial' as const, items }),
      ...(isSupport && owner
        ? { source: 'chat' as const, chat_session_id: owner.session_id }
        : { source: 'site' as const }),
      contact: {
        name: values.name,
        ...(values.email !== '' ? { email: values.email } : {}),
        ...(values.phone !== '' ? { phone: values.phone } : {}),
      },
      ...(values.organization_name !== ''
        ? { organization_name: values.organization_name }
        : {}),
      ...(shipping && values.city !== '' ? { city: values.city } : {}),
      ...(comment !== '' ? { comment } : {}),
      consent: { version: consent.data.version, accepted: true },
      confirmed: true,
    }
    previousReview.current = details.data
    void submission.confirm(
      body,
      isSupport && owner
        ? {
            'X-Chat-Token':
              owner.session_token as import('../api/types').SecretToken,
          }
        : undefined,
    )
  }
  const refresh = () => {
    setAccepted(false)
    setConfirmed(false)
    setAttempt((n) => n + 1)
  }
  if (state.kind === 'success')
    return (
      <main className="wrap request-shell" ref={anchor} tabIndex={-1}>
        {submission.succeededFor(isSupport ? 'support' : 'commercial') ? (
          <Receipt receipt={state.receipt} isSupport={isSupport} />
        ) : (
          <p role="status">
            Предыдущая заявка успешно сохранена. Новая заявка ещё не создана.
          </p>
        )}
        <div className="request-actions">
          {onNew && (
            <button className="btn primary-button" onClick={onNew}>
              {isSupport
                ? 'Начать новое независимое обращение с сайта'
                : 'Начать новую коммерческую заявку'}
            </button>
          )}
          <button className="btn ghost secondary-button" onClick={onBack}>
            Вернуться в каталог
          </button>
        </div>
      </main>
    )
  const notices = <>
        {isSupport && (
          <>
            <p>
              Опишите проблему и проверьте окончательный текст. Предложенный
              черновик можно полностью изменить. Обращение будет создано только
              после подтверждения и отправки.
            </p>
            <p>
              {owner
                ? 'Обращение связано с вашей сессией чата.'
                : 'Самостоятельное обращение с сайта.'}
            </p>
            {onChat && (
              <button className="text-button" onClick={onChat}>
                Вернуться в чат
              </button>
            )}
          </>
        )}
        {isSupport && independentRequested && owner && (
          <section aria-label="Новое независимое обращение">
            <p>
              Сейчас открыт черновик из чата. Для независимого обращения
              подтвердите отделение от чата. Введённые текст и контакты
              сохранятся; согласие и отправку потребуется подтвердить заново.
            </p>
            <button type="button" disabled={!editing} onClick={onIndependent}>
              Продолжить независимо от чата
            </button>
            <button type="button" onClick={onKeepChat}>
              Вернуться к черновику чата
            </button>
          </section>
        )}
        {state.kind === 'recovered' && (
          <p role="alert" className="inline-error">
            Исход предыдущей отправки неизвестен. После обновления страницы
            исходное тело с контактами не сохраняется; безопасно повторить его
            невозможно. Не создавайте новую заявку до проверки у менеджера:
            предыдущая могла быть принята. Если сохранился номер, сообщите его
            менеджеру. Не передавайте секреты из браузера.
          </p>
        )}
        {state.kind === 'storage_error' && (
          <p role="alert" className="inline-error">
            Не удалось обеспечить безопасное сохранение отправки. Отправка
            заблокирована. Проверьте разрешения браузера; если уже отправляли
            заявку, уточните результат у менеджера перед новой попыткой.
          </p>
        )}
        {state.kind === 'uncertain' && (
          <div role="alert" className="inline-error">
            <p>
              Результат отправки пока неизвестен: заявка могла быть принята.
              Повтор отправит тот же подтверждённый запрос. Не обновляйте
              страницу и не создавайте новую заявку; при длительной
              недоступности обратитесь к менеджеру.
            </p>
            <button
              className="primary-button"
              onClick={() => void submission.retry()}
            >
              Повторить отправку
            </button>
          </div>
        )}
        {state.kind === 'sending' && (
          <p role="status">Отправляем заявку… Дождитесь подтверждения.</p>
        )}
        {state.kind === 'rate_limited' && <div role="alert" className="inline-error">
          <p>Слишком много запросов. Данные и подтверждённый запрос сохранены в открытой форме. Повтор станет доступен через {Math.max(0, Math.ceil((state.retryAt - now) / 1000))} сек. Автоматическая отправка не выполняется.</p>
          <button className="primary-button" disabled={now < state.retryAt} onClick={() => void submission.retry()}>Повторить после ограничения</button>
        </div>}
        {state.kind === 'rejected' && (
          <div role="alert" className="inline-error">
            <p>{messages[state.reason]}</p>
            {isSupport && owner && state.reason === 'chat_expired' && (
              <button
                type="button"
                className="secondary-button"
                onClick={() => {
                  if (submission.review(true)) {
                    setSiteFallback(true)
                    onIndependent?.()
                    refresh()
                  }
                }}
              >
                Оформить независимо от чата
              </button>
            )}
            {['catalog_changed', 'consent_changed', 'validation'].includes(
              state.reason,
            ) && (
              <button
                className="secondary-button"
                onClick={() => {
                  if (submission.review()) refresh()
                }}
              >
                Пересмотреть заявку
              </button>
            )}
          </div>
        )}
        {source.mode !== 'api' && (
          <p role="alert">Отправка на демонстрационных fixtures недоступна.</p>
        )}
  </>
  const reviewForm = (
        <form id={isSupport ? "support-form" : "request-confirmation"} noValidate onSubmit={submit}>
          {isSupport && <fieldset disabled={!editing} className="request-fields f2">
            <legend>Контактные данные</legend>
            <p>Укажите хотя бы один контакт: email или телефон.</p>
            {(Object.keys(emptyForm) as (keyof FormValues)[])
              .filter((key) => key !== 'city' || shipping)
              .map((key) => {
                const labels = {
                  name: 'Контактное имя',
                  email: 'Email',
                  phone: 'Телефон',
                  organization_name: 'Организация (необязательно)',
                  city: 'Город доставки (необязательно)',
                  comment: isSupport
                    ? 'Описание проблемы *'
                    : 'Комментарий (необязательно)',
                }
                const id = `${isSupport ? 'support' : 'request'}-${key}`
                const props = {
                  id,
                  className: 'in',
                  value: values[key],
                  // DOM maxLength counts UTF-16 units. Validate support's 2000
                  // Unicode characters separately, without clipping emoji text.
                  maxLength:
                    key === 'comment'
                      ? isSupport
                        ? 4000
                        : 2000
                      : key === 'email'
                        ? 254
                        : key === 'phone'
                          ? 32
                          : 200,
                  'aria-invalid': touched && !!errors[key],
                  'aria-describedby':
                    touched && errors[key] ? `${id}-error` : undefined,
                  onChange: (
                    event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>,
                  ) => {
                    setValues((v) => ({ ...v, [key]: event.target.value }))
                    setConfirmed(false)
                  },
                }
                return (
                  <label className="f" key={key} htmlFor={id}>
                    {labels[key]}
                    {key === 'name' && ' *'}
                    {key === 'comment' ? (
                      <textarea {...props} required={isSupport} rows={4} />
                    ) : (
                      <input
                        {...props}
                        type={
                          key === 'email'
                            ? 'email'
                            : key === 'phone'
                              ? 'tel'
                              : 'text'
                        }
                        required={key === 'name'}
                        autoComplete={
                          key === 'name'
                            ? 'name'
                            : key === 'email'
                              ? 'email'
                              : key === 'phone'
                                ? 'tel'
                                : key === 'organization_name'
                                  ? 'organization'
                                  : 'address-level2'
                        }
                      />
                    )}
                    {touched && errors[key] && (
                      <span id={`${id}-error`} role="alert">
                        {errors[key]}
                      </span>
                    )}
                  </label>
                )
              })}
            {touched && errors.channel && (
              <p role="alert" className="inline-error">
                {errors.channel}
              </p>
            )}
          </fieldset>}
          {!isSupport && (() => {
            const identityLine = [values.organization_name.trim(), values.name.trim()].filter(Boolean).join(' · ')
            const contactLine = [values.phone.trim(), values.email.trim()].filter(Boolean).join(' · ')
            return (
              <section aria-label="Данные для отправки">
                <h2>Проверьте данные заявки</h2>
                {identityLine && <p>{identityLine}</p>}
                {contactLine && <p>{contactLine}</p>}
                {shipping && values.city && <p>Город доставки: {values.city}</p>}
                {comment && <p className="consent-text">{comment}</p>}
                {details.status === 'success' && selection.items.length > 0 && <ul aria-label="Позиции к подтверждению">
                  {selection.items.map((row) => {
                    const item = details.data.find((detail) => detail.id === row.item_id)?.item
                    return <li key={row.item_id}>{item
                      ? `${item.name} · ${item.sku} · ${row.qty} ${item.unit} · ${item.price === null ? 'Цена по запросу' : formatPrice(item.price) + ' RUB за ' + item.unit}`
                      : 'Позиция недоступна'}</li>
                  })}
                </ul>}
                {selection.items.length > 0 && details.status === 'success' && <p>Известная часть стоимости: {formatKopecks(subtotal)} RUB</p>}
                {!selection.items.length && <p role="alert">Добавьте позиции из каталога, чтобы оформить коммерческую заявку. <button type="button" className="text-button" onClick={() => { closeReview(); onBack() }}>Перейти в каталог</button></p>}
                {!touched && errors.city && <p role="alert">{errors.city}</p>}
                {touched && Object.values(errors).map((error) => <p key={error} role="alert">{error}</p>)}
                {addressProblem && <p role="alert">{addressProblem}</p>}
              </section>
            )
          })()}
          <section aria-label="Политика до отправки">
            <a href="/privacy-policy" target="_blank" rel="noopener noreferrer">
              Открыть политику обработки персональных данных
            </a>
            {policy.status === 'loading' && (
              <p role="status">Загружаем политику…</p>
            )}
            {(policy.status === 'error' ||
              (policy.status === 'success' &&
                consent.data &&
                policy.data.consent_version !== consent.data.version)) && (
              <p role="alert">
                Политика недоступна или документы изменились. Галочки и отправка
                заблокированы до загрузки действующих документов. Повторите загрузку;
                если ошибка сохраняется, обратитесь к владельцу портала.
                <button type="button" onClick={refresh} disabled={!editing}>
                  Обновить документы
                </button>
              </p>
            )}
            {policy.data && !policy.data.collection_enabled && (
              <p role="status">
                Приём новых заявок временно недоступен. Политику можно прочитать
                ниже.
              </p>
            )}
            {policy.data && (
              <details>
                <summary>Прочитать политику и порядок обращения</summary>
                <PrivacyPolicy policy={policy.data} />
              </details>
            )}
          </section>
          <section
            className="consent-panel"
            aria-label="Согласие на обработку данных"
            aria-busy={consent.status === 'loading'}
          >
            <h2>Согласие на обработку данных</h2>
            {consent.status === 'loading' && (
              <p role="status">Загружаем действующий текст…</p>
            )}
            {consent.status === 'error' && (
              <p role="alert">
                Не удалось загрузить согласие. Отправка заблокирована.{' '}
                <button
                  type="button"
                  className="text-button"
                  disabled={!editing}
                  onClick={refresh}
                >
                  Повторить загрузку согласия
                </button>
              </p>
            )}
            {consent.data && (
              <>
                {consent.data.version.startsWith('SYNTHETIC-') && (
                  <p className="inline-error">
                    Только синтетическое демо. Этот текст не утверждён юристом;
                    не вводите реальные персональные данные.
                  </p>
                )}
                <p>Версия: {consent.data.version}</p>
                <p>Цель: {consent.data.purpose}</p>
                <p className="consent-text">{consent.data.text}</p>
              </>
            )}
            <label className="check-label">
              <input
                type="checkbox"
                disabled={!editing || !documentsReady}
                checked={accepted}
                onChange={(event) => {
                  setAccepted(event.target.checked)
                  setConfirmed(false)
                }}
              />
              Я прочитал(а) текст и явно принимаю согласие этой версии
            </label>
            {touched && !accepted && (
              <p role="alert">Необходимо явно принять действующее согласие.</p>
            )}
          </section>
          {isSupport && (
            <section aria-label="Окончательное описание">
              <h2>Окончательное описание проблемы</h2>
              <p className="consent-text">
                {values.comment || 'Описание пока не заполнено.'}
              </p>
            </section>
          )}
          <label className="check-label">
            <input
              type="checkbox"
              disabled={!ready}
              checked={confirmed}
              onChange={(event) => setConfirmed(event.target.checked)}
            />
            {isSupport
              ? 'Подтверждаю окончательное описание проблемы, контакты и отправку обращения'
              : 'Подтверждаю показанные позиции, количества, предварительные суммы и введённые данные'}
          </label>
          {touched && !confirmed && (
            <p role="alert">Подтвердите показанную заявку.</p>
          )}
          <p>
            Неизвестные цены и доставка уточняются менеджером. Отправка не
            означает договор, счёт или оплату.
          </p>
          <button className="btn" disabled={!ready} type="submit">
            Подтвердить и отправить заявку
          </button>
        </form>
  )
  if (isSupport) return (
    <main className="wrap request-shell" ref={anchor} tabIndex={-1}>
      <div className="wrap pg">
        <h1 id="support-title">Обращение к специалисту</h1>
        <p className="lead">Опишите неисправность и оставьте контакты — специалист свяжется с вами для консультации и подбора решения.</p>
      </div>
      <section className="reqgrid" aria-labelledby="support-title">
        <div className="panel form r">{notices}{reviewForm}</div>
      </section>
    </main>
  )

  const requestUnavailable = !editing || !documentsReady
  const reviewBlocked = details.status !== 'success' || unavailable || needsReview
  return (
    <main ref={anchor} tabIndex={-1}>
      <div className="wrap">
        <div className="wrap pg">
          <h1>Заявка</h1>
          <p className="lead">Заполните данные учреждения. После отправки мы пришлём счёт или коммерческое предложение.</p>
        </div>
        <div className="reqgrid">
          <ReferenceRequestForm values={values} onField={setField} disabled={!editing} shipping={shipping}
            address={address} onAddress={setAddress}
            addressEditable={shipping || !selection.items.length || unavailable || details.status !== 'success'}
            checked={formChecked} onCheck={setFormChecked} onReview={(reviewAddress) => {
              setAddress(reviewAddress)
              if (!selection.items.length && values.comment.trim() && onEmptyRequest) {
                const { city: _city, ...draft } = values
                onEmptyRequest(draft)
                return
              }
              setShowReview(true)
            }} />
          <aside className="side">
            <section className="panel" aria-label="Обзор позиций" aria-busy={details.status === 'loading' && selection.items.length > 0}>
              <h3>Состав заявки</h3>
              <div id="items">
              {selection.items.length === 0 ? (
                <p className="empty">Заявка пуста. <a href="zapchasti.html" className="link" onClick={(event) => followPortalLink(event, onBack)}>Добавьте детали из каталога</a> или опишите задачу в комментарии.</p>
              ) : <>
            {details.status === 'loading' && (
              <p role="status">Загружаем актуальные позиции…</p>
            )}
            {details.status === 'error' && (
              <p role="alert">
                Каталог недоступен. Отправка заблокирована.{' '}
                <button
                  className="text-button"
                  onClick={refresh}
                  disabled={!editing}
                >
                  Повторить загрузку каталога
                </button>
              </p>
            )}
            {details.status === 'success' && (
              <>
                {selection.items.map((row) => {
                  const item = details.data.find(
                    (v) => v.id === row.item_id,
                  )?.item
                  return (
                    <div className="item" key={row.item_id}>
                      {item ? (
                        <>
                          <div className="ph request-item-photo"><ItemImage item={item} /></div>
                          <div>
                            <b>{item.name}</b><small>{item.sku}</small>
                            <small>{item.price === null
                              ? 'Цена по запросу'
                              : `${formatPrice(item.price)} RUB за ${item.unit}`}</small>
                          </div>
                          <span className="qty">
                            <button type="button" disabled={!editing || row.qty <= 1} data-d={row.item_id} aria-label={`Меньше ${item.sku}`} onClick={() => { selection.setQty(row.item_id, row.qty - 1); setConfirmed(false) }}>−</button>
                            <span>{row.qty} ед.</span>
                            <button type="button" disabled={!editing || row.qty >= 999} data-u={row.item_id} aria-label={`Больше ${item.sku}`} onClick={() => { selection.setQty(row.item_id, row.qty + 1); setConfirmed(false) }}>+</button>
                          </span>
                          <button type="button" disabled={!editing} data-x={row.item_id} aria-label={`Удалить ${item.sku}`} onClick={() => { selection.remove(row.item_id); setConfirmed(false) }}>×</button>
                          <CatalogChanges
                            previous={
                              previousReview.current?.find(
                                (v) => v.id === row.item_id,
                              )?.item
                            }
                            current={item}
                          />
                          {item.revision !== row.revision && (
                            <div role="alert" className="revision-note">
                              <p>
                                Позиция изменилась: выбранная ревизия{' '}
                                {row.revision}, текущая {item.revision}. Выше
                                показаны актуальные название, цена и доставка.
                                Проверьте их.
                              </p>
                              <button
                                className="secondary-button"
                                disabled={!editing}
                                onClick={() => {
                                  selection.acceptRevision(
                                    row.item_id,
                                    row.revision,
                                    item.revision,
                                  )
                                  setConfirmed(false)
                                }}
                              >
                                Принять обновление {item.sku}
                              </button>
                            </div>
                          )}
                        </>
                      ) : (
                        <p role="alert">
                          Позиция {row.item_id} недоступна. Её нельзя отправить;
                          удалите её в каталоге.
                        </p>
                      )}
                    </div>
                  )
                })}
              </>
            )}
            {details.status === 'success' && !unavailable && (
              <>
                <p className="total">{subtotalLabel} <b>{formatKopecks(subtotal)} RUB</b></p>
                {unknown > 0 && <p className="tip">Позиций без известной цены: {unknown}. Полная стоимость позиций уточняется.</p>}
                {shipping && <p className="tip">Требуется доставка. Стоимость доставки и общая сумма уточняются менеджером.</p>}
              </>
            )}
              </>}
              </div>
            </section>
            <section className="panel">
              <h3>Доставка СДЭК</h3>
              {details.status === 'success' && selection.items.length > 0 && !unavailable && !shipping ? (
                <p className="tip">Для выбранных позиций доставка СДЭК не требуется.</p>
              ) : (
                <>
                  <DeliveryEstimate value={values.city} disabled={!editing} onChange={(city) => setField('city', city)} fieldId="c2" />
                  <p className="tip calc-note">Итоговая цена и условия оплаты согласуются после отправки заявки.</p>
                </>
              )}
            </section>
          </aside>
        </div>
        {!reviewVisible && notices}
        {!reviewVisible && requestUnavailable && (consent.status === 'error' || policy.status === 'error' || (policy.status === 'success' && !documentsReady && consent.status === 'success')) && (
          <p role="alert">Документы для оформления недоступны. Отправка заблокирована. <button type="button" className="link" onClick={refresh}>Обновить документы</button></p>
        )}
        <ServicePrices source={source} />
      </div>
      {reviewVisible && (
        <dialog ref={review} className="panel request-review" aria-labelledby="review-heading"
          onCancel={(event) => { event.preventDefault(); closeReview() }}>
          <h2 id="review-heading">Проверка заявки перед отправкой</h2>
          {notices}
          {reviewBlocked && selection.items.length > 0 && <p role="alert">
            Проверьте позиции и редакции в составе заявки. Для этого вернитесь к форме.
          </p>}
          <button type="button" className="text-button" onClick={closeReview}>Вернуться к форме</button>
          {reviewForm}
        </dialog>
      )}
    </main>
  )
}
