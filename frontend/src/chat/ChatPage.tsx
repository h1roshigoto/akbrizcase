import {
  Fragment,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type FormEvent,
} from 'react'
import type { CatalogSource } from '../api/catalog'
import type { ChatInput } from '../api/httpChat'
import type { ChatReply, UUID } from '../api/types'
import { MAX_REQUEST_ITEMS, type Selection } from '../state/selection'
import { ChatController } from './controller'
import { DiagnosisMenu } from './DiagnosisMenu'
import { symptoms, type DiagnosisChoice } from './diagnosisChoice'
import { isSupportAction, preferredSupportAction } from './supportAction'
import { ReplyView } from './ReplyView'
import detector from '../design/assets/detector.png'

export function ChatPage({
  controller,
  catalog,
  selection,
  onItem,
  onRequest,
  onSupport,
  onBack,
  presentation = 'chat',
  onPresentation,
}: {
  controller: ChatController
  catalog: CatalogSource
  selection: Selection
  onItem: (id: UUID) => void
  onRequest: () => void
  onSupport?: (
    draft: string | null,
    owner: { session_id: UUID; session_token: string },
  ) => void
  onBack: () => void
  presentation?: 'chat' | 'steps'
  onPresentation?: (view: 'chat' | 'steps') => void
}) {
  const state = useSyncExternalStore(controller.subscribe, controller.snapshot)
  const [opened, setOpened] = useState(false)
  const [text, setText] = useState('')
  const [actionBusy, setActionBusy] = useState(false)
  const actionLock = useRef(false)
  const alive = useRef<AbortController | null>(null)
  const msgsRef = useRef<HTMLDivElement | null>(null)
  const [notice, setNotice] = useState<{ mode: typeof presentation; text: string } | null>(null)
  const actionNotice = notice?.mode === presentation ? notice.text : ''
  const setActionNotice = (text: string) => setNotice(text ? { mode: presentation, text } : null)
  useEffect(() => {
    const lifetime = new AbortController()
    alive.current = lifetime
    void controller.open().then(() => {
      if (!lifetime.signal.aborted) setOpened(true)
    })
    return () => {
      lifetime.abort()
    }
  }, [controller])
  const disabled =
    state.busy || !state.ready || state.pending || actionBusy || !opened
  const reply = opened ? state.reply : null
  const currentExchange = state.messages.find(m => m.state_version === state.version)
  const systemReply = reply?.resolution === 'no_match' && (
    (state.version === 0 && !reply.sources.length && !reply.items.length &&
      reply.actions.every(isSupportAction) && reply.buttons.every(button => button.input.type === 'select_mode')) ||
    (currentExchange && state.controlMessageIds.has(currentExchange.message_id))
  )
  const activeDiagnosis = reply?.mode === 'diagnose' && reply.resolution !== 'no_match' && state.version > 0
  const visibleNotice = /^Режим (переключён|подтверждён) сервером\./.test(state.notice) ? '' : state.notice
  const mode = useRef(presentation)
  const modeRevision = useRef(0)
  useEffect(() => {
    mode.current = presentation
    modeRevision.current++
    setNotice(null)
  }, [presentation])
  useEffect(() => {
    if (presentation !== 'chat') return
    if (state.version <= 0 && state.pendingUserText === null) return
    const box = msgsRef.current
    if (box) box.scrollTop = box.scrollHeight
  }, [presentation, state.version, state.pendingUserText])
  const support = (action?: ChatReply['actions'][number]) => {
    if (disabled || actionLock.current) return
    const owner = controller.supportContext(action)
    if (owner && onSupport)
      onSupport(action && 'comment_draft' in action.payload ? action.payload.comment_draft ?? null : null, owner)
  }
  const specialist = (step: boolean) => onSupport && (
    <button className={step ? 'wz-o' : 'chip'} disabled={disabled} onClick={() => support(systemReply && reply ? preferredSupportAction(reply.actions) : undefined)}>
      Связаться со специалистом
    </button>
  )
  const act = async (action: ChatReply['actions'][number]) => {
    const current = controller.snapshot()
    if (
      actionLock.current ||
      disabled ||
      current.reply !== reply ||
      current.busy ||
      current.pending ||
      !reply?.actions.includes(action)
    )
      return
    const signal = alive.current!.signal
    const initiatedIn = modeRevision.current
    const currentPanel = () => !signal.aborted && modeRevision.current === initiatedIn
    actionLock.current = true
    setActionBusy(true)
    setActionNotice('')
    try {
      if (action.type === 'open_item') {
        await catalog.getItem(action.payload.item_id, null, signal)
        if (currentPanel()) onItem(action.payload.item_id)
      } else if (
        action.type === 'open_request_form' &&
        action.payload.kind === 'commercial'
      ) {
        const suggestions = action.payload.items
        // Reload every public position. Server prices/revisions never come from chat/storage.
        const cards = await Promise.all(
          suggestions.map((s) => catalog.getItem(s.item_id, null, signal)),
        )
        if (currentPanel()) {
          const result = selection.addSuggestions(
            cards.map((card, i) => ({ card, qty: suggestions[i]!.qty })),
          )
          if (!result) {
            setActionNotice(
              `Не удалось подготовить заявку. В одной заявке допускается не более ${MAX_REQUEST_ITEMS} уникальных позиций. Проверьте выбранное. Список не изменён, заявка не отправлена.`,
            )
            return
          }
          onRequest()
        }
      }
    } catch {
      if (currentPanel())
        setActionNotice(
          'Не удалось подготовить действие. Проверьте доступность позиций и лимит выбранного, затем повторите. Заявка не отправлена.',
        )
    } finally {
      actionLock.current = false
      if (!signal.aborted) setActionBusy(false)
    }
  }
  const openItem = (id: UUID) => {
    const action = reply?.actions.find(
      (a) => a.type === 'open_item' && a.payload.item_id === id,
    )
    if (action) void act(action)
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (disabled || !text.trim() || text.length > 1000) return
    const submitted = text
    void (async () => {
      const current = controller.snapshot()
      const inDiagnosis = current.reply?.mode === 'diagnose' && current.reply.buttons.some(b => b.input.type === 'button')
      if (current.reply?.mode === 'diagnose' && !inDiagnosis) {
        await controller.send({ type: 'select_mode', mode: 'knowledge' })
        const next = controller.snapshot()
        if (mode.current !== 'chat' || !next.ready || next.error || next.pending || next.reply?.mode !== 'knowledge') return
      }
      await controller.send({ type: 'text', value: submitted })
      const result = controller.snapshot()
      if (!result.error && !result.pending && !result.notice)
        setText(value => value === submitted ? '' : value)
    })()
  }
  const chooseProblem = (problem: DiagnosisChoice['problem']) => {
    controller.chooseDiagnosis({ problem, model: null })
    setActionNotice('')
  }
  const resetDiagnosis = () => {
    setActionNotice('')
    // Same-mode selection preserves the server's pinned tree.
    if (activeDiagnosis) void controller.send({ type: 'select_mode', mode: 'knowledge' })
    else controller.chooseDiagnosis(null)
  }
  const startDiagnosis = async (input: ChatInput) => {
    if (disabled) return
    setActionNotice('')
    if (controller.snapshot().reply?.mode !== 'diagnose') {
      await controller.send({ type: 'select_mode', mode: 'diagnose' })
      const current = controller.snapshot()
      if (!current.ready || current.error || current.pending || current.reply?.mode !== 'diagnose') return
    }
    await controller.send(input)
  }
  const askIndicator = async (name: string) => {
    if (disabled) return
    if (presentation === 'steps') onPresentation?.('chat')
    if (controller.snapshot().reply?.mode !== 'knowledge')
      await controller.send({ type: 'select_mode', mode: 'knowledge' })
    const next = controller.snapshot()
    if (next.ready && !next.error && !next.pending && next.reply?.mode === 'knowledge')
      await controller.send({ type: 'text', value: `Индикатор: ${name}` })
  }
  const currentReply = (step: boolean) => reply && !systemReply && <ReplyView
    reply={reply}
    current
    step={step}
    disabled={disabled}
    onInput={input => { setActionNotice(''); void controller.send(input) }}
    onAction={action => void act(action)}
    {...(onSupport && { onSpecialist: support })}
    onItem={openItem}
  />
  const diagnosis = (step: boolean) => {
    if (activeDiagnosis) return null
    const content = state.diagnosis ? <DiagnosisMenu disabled={disabled} choice={state.diagnosis}
      onChoose={choice => controller.chooseDiagnosis(choice)} onStart={input => void startDiagnosis(input)}
      specialist={<div className={step ? 'wz-opts' : 'chips'}>{specialist(step)}</div>} /> :
    <section className={step ? 'wizard-step' : 'm bot'} aria-label="Начало диагностики">
      <h3 className="wz-q">Что случилось?</h3>
      <div className={step ? 'wz-opts' : 'chips'}>
        {symptoms.map(problem => <button className={step ? 'wz-o' : 'chip'} disabled={disabled} key={problem}
          onClick={() => chooseProblem(problem)}>{problem}</button>)}
        {specialist(step)}
      </div>
    </section>
    return systemReply || (step && reply?.mode !== 'diagnose')
      ? <article aria-label="Актуальный ответ">{content}</article>
      : content
  }
  const recovery = <>
    {state.storageFailed && <p className="inline-error" role="alert">Хранилище сессии недоступно или запись не удалась. Восстановление после обновления страницы и сохранение запроса для повтора не гарантируются.</p>}
    {visibleNotice && <p role="status">{visibleNotice}</p>}
    {state.error && <p className="inline-error" role="alert">{state.error}</p>}
    {state.busy && <p role="status">Загружаем ответ…</p>}
    {actionNotice && <p role="status">{actionNotice}</p>}
    <div className="assistant-recovery">
      {state.terminal ? <button className="chip" disabled={state.busy} onClick={() => void controller.start()}>Создать новую сессию</button> : <>
        {(state.error || visibleNotice || state.pending) && <button className="chip" disabled={state.busy || actionBusy} onClick={() => void controller.refresh()}>Перечитать сессию</button>}
        {state.pending && <button className="chip" disabled={state.busy || actionBusy} onClick={() => void controller.retry()}>Повторить тот же запрос</button>}
      </>}
    </div>
  </>
  const assistantModeLabel = reply?.mode === 'commerce'
    ? 'Поиск по каталогу'
    : reply?.mode === 'knowledge' ? 'Поиск по документам' : 'Пошаговая диагностика'
  return <main><div className="wrap restore-chat">
    <div className="wrap pg"><h1>Помощник</h1><p className="lead">Опишите, что случилось, или пройдите подбор по шагам. Ответы только по опубликованным документам.</p></div>
    <div className="chatgrid"><div className="chatcol">
      <div className="tabs" role="tablist" aria-label="Способ поиска неисправности">{(['chat','steps'] as const).map((tab, i) => <button key={tab} role="tab" type="button" id={i ? 't-wizard' : 't-chat'} aria-controls={i ? 'p-wizard' : 'p-chat'} aria-selected={presentation === tab} tabIndex={presentation === tab ? 0 : -1} onClick={() => onPresentation?.(tab)} onKeyDown={e => { if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {e.preventDefault(); onPresentation?.(i ? 'chat' : 'steps'); document.getElementById(i ? 't-chat' : 't-wizard')?.focus()} }}>{i ? 'Подбор по шагам' : 'Чат с помощником'}</button>)}</div>
      {presentation === 'chat' ? <section className="panel chat" id="p-chat" role="tabpanel" aria-labelledby="t-chat">
        <div className="top"><div className="ava"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a1 1 0 0 1 1 1v1.1A7 7 0 0 1 19 11v1h1a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1h-1v1a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3v-1H4a1 1 0 0 1-1-1v-3a1 1 0 0 1 1-1h1v-1a7 7 0 0 1 6-6.9V3a1 1 0 0 1 1-1Zm-3 9a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3Zm6 0a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3Z" /></svg></div><div><b>Помощник по МТД-КА</b>{reply && <small role="status">{assistantModeLabel}</small>}</div></div>
        <div className="msgs" id="msgs" role="log" aria-live="polite" ref={msgsRef}>
          <p className="chat-privacy">Не указывайте в чате ФИО, телефон, email и другие персональные данные. Для обращения используйте предназначенную для этого форму.</p>
          {reply && <>
            {diagnosis(false)}
            <div className="chips"><button className="chip" disabled={disabled || reply.mode === 'commerce'} onClick={() => void controller.send({type:'select_mode',mode:'commerce'})}>Нужна запчасть</button><button className="chip" disabled={disabled} onClick={() => onPresentation?.('steps')}>Подбор по шагам</button>
              {(activeDiagnosis || state.diagnosis) && <button className="chip" disabled={disabled} onClick={resetDiagnosis}>Начать заново</button>}
            </div>
            {state.next && <button className="chip" disabled={disabled} onClick={() => void controller.more()}>Загрузить предыдущие ответы</button>}
            {state.messages.filter(m => m.state_version !== state.version && !state.controlMessageIds.has(m.message_id)).map(m => <Fragment key={m.message_id}>
              {state.userMessages[m.message_id] && <div className="m me" role="group" aria-label="Ваш вопрос">{state.userMessages[m.message_id]}</div>}
              <ReplyView reply={m.reply} disabled={disabled} {...(onSupport && { onSpecialist: support })} />
            </Fragment>)}
            {!systemReply && currentExchange && state.userMessages[currentExchange.message_id] && <div className="m me" role="group" aria-label="Ваш вопрос">{state.userMessages[currentExchange.message_id]}</div>}
            {currentReply(false)}
            {reply.mode === 'commerce' && <div className="chips"><button className="chip" disabled={disabled} onClick={onBack}>Перейти в каталог</button></div>}
            {state.pendingUserText && <div className="m me" role="group" aria-label="Отправляемый вопрос">{state.pendingUserText}</div>}
          </>}
          {recovery}
        </div>
        <form className="inp" id="chatform" onSubmit={submit} autoComplete="off"><label className="sr" htmlFor="q">Сообщение</label><input className="in" id="q" value={text} onChange={e => setText(e.target.value)} disabled={disabled} placeholder="Опишите, что случилось…" maxLength={1000} /><button className="send" disabled={disabled || !text.trim()} type="submit" aria-label="Отправить"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m3 3 19 9-19 9 3-8 9-1-9-1z" /></svg></button></form>
      </section> : (
        <section className="panel wz" id="p-wizard" role="tabpanel" aria-labelledby="t-wizard">
          <div id="wizard">
            {reply ? <>
              {diagnosis(true)}
              {reply.mode === 'diagnose' && currentReply(true)}
              <div className="wz-end">
                <button className="lnk" onClick={() => onPresentation?.('chat')}>Обсудить в чате</button>
                {(activeDiagnosis || state.diagnosis) && <button className="lnk" disabled={disabled} onClick={resetDiagnosis}>Начать заново</button>}
              </div>
            </> : state.busy || !opened ? <p className="wz-lead" role="status">Подготавливаем пошаговый подбор…</p> : null}
            {actionNotice && <p role="status">{actionNotice}</p>}
            {state.terminal ? (
              <button className="wz-o" disabled={state.busy} onClick={() => void controller.start()}>Создать новую сессию</button>
            ) : (state.error || (state.pending && !state.busy)) && (
              <div className="wz-opts">
                <p role="alert">{state.pending ? 'Сначала завершите предыдущий запрос к помощнику.' : 'Не удалось продолжить пошаговый подбор. Перечитайте сессию.'}</p>
                <button className="wz-o" disabled={state.busy || actionBusy} onClick={() => void controller.refresh()}>Перечитать сессию</button>
                {state.pending && <button className="wz-o" disabled={state.busy || actionBusy} onClick={() => void controller.retry()}>Повторить тот же запрос</button>}
              </div>
            )}
          </div>
        </section>
      )}
    </div><aside className="side"><section className="panel"><h3>Что показывает панель?</h3>
      <div className="panelimg"><div className="arch" aria-hidden="true"><div className="top" /><div className="post l"><i className="led" /></div><div className="post r"><i className="led" /></div></div><img data-slot="" src={detector} alt="" loading="lazy" /><button className="hot g" type="button" disabled={disabled} aria-label="Индикатор «Готов»" onClick={() => void askIndicator('Готов')} /><button className="hot a" type="button" disabled={disabled} aria-label="Индикатор «Тревога»" onClick={() => void askIndicator('Тревога')} /></div>
      <p className="hint">Нажмите на индикатор на изображении, и помощник уточнит, что он означает.</p><div className="legend"><span><i className="g" />Готов</span><span><i className="a" />Тревога</span></div>
    </section><section className="panel"><h3>Документы по теме</h3><a className="doc" href="#docs"><b>Нормативные акты и документы завода</b><small>Опубликованные источники</small></a></section></aside></div>
  </div></main>
}
