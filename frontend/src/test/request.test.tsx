import { policyFixture } from './privacyFixture'
import { StrictMode, useState } from 'react'
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'
import { fixtures } from '../api/fixtures'
import { fixtureCatalog } from '../api/fixtureCatalog'
import { CatalogError, type CatalogSource } from '../api/catalog'
import type { CatalogItem, OrderReceipt } from '../api/types'
import { httpOrders, type OrdersSource } from '../api/httpOrders'
import { RequestPage } from '../pages/RequestPage'
import { CatalogPage } from '../pages/CatalogPage'
import { PENDING_KEY, Submission } from '../state/submission'
import { validEmail } from '../state/requestForm'
import { SELECTION_KEY, useSelection } from '../state/selection'
import App from '../App'

const product = fixtures.catalog_item
const service = {
  ...product,
  ...fixtures.catalog_page.items[1]!,
  description: '',
  attributes: {},
} as CatalogItem
const consent = fixtures.consent_text
const source: CatalogSource = { ...fixtureCatalog, mode: 'api' }
const orders = (): OrdersSource => ({
  getPolicy: vi.fn().mockResolvedValue(policyFixture),
  getConsent: vi.fn().mockResolvedValue(consent),
  submit: vi.fn().mockResolvedValue({
    kind: 'success',
    status: 201,
    receipt: fixtures.receipt,
  }),
})
const saved = (items: CatalogItem[] = [product]) =>
  sessionStorage.setItem(
    SELECTION_KEY,
    JSON.stringify(
      items.map((item) => ({
        item_id: item.id,
        qty: 2,
        revision: item.revision,
      })),
    ),
  )
function Harness({
  api,
  catalog = source,
  support,
}: {
  api: OrdersSource
  catalog?: CatalogSource
  support?: import('../pages/RequestPage').SupportContext
}) {
  const selection = useSelection()
  const [submission] = useState(() => new Submission(api))
  return (
    <RequestPage
      source={catalog}
      {...(support ? { support } : {})}
      orders={api}
      selection={selection}
      submission={submission}
      active
      onBack={() => {}}
    />
  )
}
const send = () =>
  screen.getByRole('button', { name: 'Подтвердить и отправить заявку' })
const accept = () => screen.getByRole('checkbox', { name: /Я прочитал/ })
const confirm = () =>
  screen.getByRole('checkbox', { name: /Подтверждаю показанные/ })
const nameField = () => screen.getByLabelText(/Контактное имя|Контактное лицо/)
const emailField = () => screen.getByLabelText(/^Email$|^E-mail/)
const reviewAction = () => screen.getByRole('button', { name: 'Отправить заявку' })
function prepareCommercial() {
  if (!screen.queryByRole('heading', { name: 'Данные учреждения' })) return
  fireEvent.change(screen.getByLabelText(/Название учреждения/), { target: { value: 'Synthetic facility' } })
  fireEvent.change(screen.getByLabelText(/^Телефон/), { target: { value: '89000000001' } })
  const checkbox = screen.getByRole('checkbox', { name: /Согласен на обработку/ }) as HTMLInputElement
  if (!checkbox.checked) fireEvent.click(checkbox)
}
function enterReview() {
  if (screen.queryByRole('dialog')) return
  fireEvent.click(reviewAction())
}
async function fillFields() {
  fireEvent.change(nameField(), { target: { value: '  Synthetic Buyer  ' } })
  fireEvent.change(emailField(), { target: { value: 'buyer@example.invalid' } })
  fireEvent.change(screen.getByLabelText(/^(Комментарий|Описание проблемы)/), {
    target: { value: '  exact\ncomment  ' },
  })
  prepareCommercial()
}
async function fill() {
  await fillFields()
  if (screen.queryByRole('button', { name: 'Отправить заявку' })) enterReview()
  await waitFor(() => expect((send() as HTMLButtonElement).disabled).toBe(false))
}
const exactComment = '  exact\ncomment  '
it('keeps the fixed prefix, rejects excessive digits and blocks incomplete Russian numbers', async () => {
  saved()
  const api = orders()
  render(<Harness api={api} />)
  await fillFields()
  const phone = screen.getByLabelText(/^Телефон/) as HTMLInputElement
  await userEvent.clear(phone)
  expect(phone.value).toBe('+7')
  expect(phone.autocomplete).toBe('tel')
  expect(phone.inputMode).toBe('tel')
  fireEvent.change(phone, { target: {value:'+7999'} })
  expect(phone.value).toBe('+7 (999) ')
  fireEvent.change(phone, { target: {value:'+799912345678'} })
  expect(phone.value).toBe('+7 (999) ')
  fireEvent.click(reviewAction())
  expect(screen.getByText('Введите десять цифр после +7.')).toBeTruthy()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(api.submit).not.toHaveBeenCalled()
})

it('normalizes the live name without changing remaining case and shows an accessible email format error only as applicable', async () => {
  saved()
  const api = orders()
  render(<Harness api={api} />)
  await fillFields()
  fireEvent.change(nameField(), { target: {value: "  ёлкин john o'neill mcDONALD  "} })
  expect((nameField() as HTMLInputElement).value).toBe("  Ёлкин John O'neill McDONALD  ")
  const email = emailField()
  fireEvent.change(email, { target: {value:'user@-host.example'} })
  fireEvent.blur(email)
  const error = 'Введите корректный адрес электронной почты'
  expect(email.getAttribute('aria-invalid')).toBe('true')
  expect(document.getElementById(email.getAttribute('aria-describedby')!)?.textContent).toBe(error)
  expect(screen.getByRole('alert').textContent).toBe(error)
  fireEvent.change(email, { target: {value:'x.name+orders@пример.рф'} })
  expect(email.getAttribute('aria-invalid')).toBe('false')
  expect(screen.queryByText(error)).toBeNull()
  expect(screen.getByText('Не удалось проверить существование адреса')).toBeTruthy()
  expect(api.submit).not.toHaveBeenCalled()
})

it('allows backend-compatible address syntax and rejects internal comments or non-domain input', () => {
  for (const address of ['user@example.com', 'x.name+orders@example.com', '"x..y"(tag)@example.com',
    '(outer(inner))x@example.com', 'x@−host.example', 'user@a。b.com']) expect(validEmail(address), address).toBe(true)
  for (const address of ['x(comment)y@example.com', 'x..y@example.com', 'x@пример.рф:81',
    'user@-host.example', 'почта@example.com']) expect(validEmail(address), address).toBe(false)
})
async function approve() {
  await waitFor(() => expect((accept() as HTMLInputElement).disabled).toBe(false))
  fireEvent.click(accept())
  fireEvent.click(confirm())
  fireEvent.click(send())
}
beforeEach(() => {
  vi.stubGlobal('crypto', {
    randomUUID: vi.fn().mockReturnValue('00000000-0000-4000-8000-000000000001'),
    getRandomValues: vi.fn((b: Uint8Array) => b.fill(7)),
  })
})

it('requires a meaningful support comment, resets confirmation and sends exact site text without selection', async () => {
  const api = orders()
  render(<Harness api={api} support={{ draft: null, owner: null }} />)
  await fill()
  fireEvent.change(screen.getByLabelText(/^(Комментарий|Описание проблемы)/), {
    target: { value: '   ' },
  })
  fireEvent.click(accept())
  const approval = screen.getByRole('checkbox', {
    name: /Подтверждаю окончательное/,
  })
  fireEvent.click(approval)
  fireEvent.click(send())
  expect(api.submit).not.toHaveBeenCalled()
  expect(screen.getByText(/Опишите проблему:/)).toBeTruthy()
  const exact = '  <img src=x onerror=alert(1)>\nSYNTHETIC-036 edited  '
  fireEvent.change(screen.getByLabelText(/^(Комментарий|Описание проблемы)/), {
    target: { value: exact },
  })
  expect((approval as HTMLInputElement).checked).toBe(false)
  expect(screen.getByLabelText('Окончательное описание').textContent).toContain(
    exact,
  )
  expect(document.querySelector('[onerror]')).toBeNull()
  fireEvent.click(approval)
  fireEvent.click(send())
  await screen.findByRole('heading', {
    name: `Заявка №${fixtures.receipt.number}`,
  })
  const call = vi.mocked(api.submit).mock.calls[0]!
  expect(JSON.parse(call[0])).toMatchObject({
    kind: 'support',
    items: [],
    comment: exact,
    source: 'site',
  })
  expect(JSON.parse(call[0])).not.toHaveProperty('chat_session_id')
  expect(call[2]).toBeUndefined()
  expect(localStorage.length).toBe(0)
})

it('opens the direct support hash and preserves edits across catalog navigation without chat or selection', async () => {
  window.location.hash = '#support'
  const api = orders()
  render(<CatalogPage source={source} orders={api} />)
  await screen.findByRole('heading', { name: 'Обращение к специалисту' })
  await fill()
  fireEvent.click(screen.getByRole('link', { name: 'Запчасти' }))
  await screen.findByRole('heading', { name: 'Запчасти' })
  act(() => {window.location.hash = '#support'; window.dispatchEvent(new HashChangeEvent('hashchange'))})
  await screen.findByRole('heading', { name: 'Обращение к специалисту' })
  expect(
    (screen.getByLabelText(/Описание проблемы/) as HTMLTextAreaElement).value,
  ).toBe('  exact\ncomment  ')
  expect(api.submit).not.toHaveBeenCalled()
  await waitFor(() =>
    expect((send() as HTMLButtonElement).disabled).toBe(false),
  )
  fireEvent.click(accept())
  fireEvent.click(
    screen.getByRole('checkbox', { name: /Подтверждаю окончательное/ }),
  )
  fireEvent.click(send())
  await screen.findByRole('heading', {
    name: `Заявка №${fixtures.receipt.number}`,
  })
  const call = vi.mocked(api.submit).mock.calls[0]!
  expect(JSON.parse(call[0])).toMatchObject({
    source: 'site',
    kind: 'support',
    items: [],
  })
  expect(JSON.parse(call[0])).not.toHaveProperty('chat_session_id')
  expect(call[2]).toBeUndefined()
})

it('keeps support edits after 410 and requires explicit site review with new secrets', async () => {
  const api = orders()
  vi.mocked(api.submit).mockResolvedValueOnce({ kind: 'chat_expired' })
  vi.mocked(crypto.randomUUID)
    .mockReturnValueOnce('00000000-0000-4000-8000-000000000010')
    .mockReturnValueOnce('00000000-0000-4000-8000-000000000011')
  vi.mocked(crypto.getRandomValues).mockImplementationOnce((bytes) => {
    new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength).fill(8)
    return bytes
  })
  render(
    <Harness
      api={api}
      support={{
        draft: 'Safe proposed draft',
        owner: { session_id: product.id, session_token: 'a'.repeat(64) },
      }}
    />,
  )
  expect(
    (
      screen.getByLabelText(
        /Комментарий|Описание проблемы/,
      ) as HTMLTextAreaElement
    ).value,
  ).toBe('Safe proposed draft')
  await fill()
  fireEvent.click(accept())
  fireEvent.click(
    screen.getByRole('checkbox', { name: /Подтверждаю окончательное/ }),
  )
  fireEvent.click(send())
  await screen.findByText(/Срок вашей сессии истёк/)
  const first = vi.mocked(api.submit).mock.calls[0]!
  expect(JSON.parse(first[0])).toMatchObject({
    source: 'chat',
    chat_session_id: product.id,
    comment: '  exact\ncomment  ',
  })
  expect(first[2]).toEqual({ 'X-Chat-Token': 'a'.repeat(64) })
  expect(api.submit).toHaveBeenCalledTimes(1)
  fireEvent.click(
    screen.getByRole('button', { name: 'Оформить независимо от чата' }),
  )
  await waitFor(() =>
    expect((send() as HTMLButtonElement).disabled).toBe(false),
  )
  expect(
    (
      screen.getByLabelText(
        /Комментарий|Описание проблемы/,
      ) as HTMLTextAreaElement
    ).value,
  ).toBe('  exact\ncomment  ')
  expect((emailField() as HTMLInputElement).value).toBe(
    'buyer@example.invalid',
  )
  expect(api.submit).toHaveBeenCalledTimes(1)
  fireEvent.click(send())
  expect(api.submit).toHaveBeenCalledTimes(1)
  fireEvent.click(accept())
  fireEvent.click(
    screen.getByRole('checkbox', { name: /Подтверждаю окончательное/ }),
  )
  fireEvent.click(send())
  await screen.findByRole('heading', {
    name: `Заявка №${fixtures.receipt.number}`,
  })
  const second = vi.mocked(api.submit).mock.calls[1]!
  expect(JSON.parse(second[0]).source).toBe('site')
  expect(JSON.parse(second[0])).not.toHaveProperty('chat_session_id')
  expect(second[2]).toBeUndefined()
  expect(second[1]['Idempotency-Key']).not.toBe(first[1]['Idempotency-Key'])
  expect(second[1]['X-Request-Token']).not.toBe(first[1]['X-Request-Token'])
})
it.each([
  { items: [product] },
  { items: [product, service] },
  { items: [service] },
])('submits real commercial contract for selection %#', async ({ items }) => {
  saved(items)
  const api = orders()
  render(
    <StrictMode>
      <Harness api={api} />
    </StrictMode>,
  )
  await fill()
  await approve()
  await screen.findByRole('heading', {
    name: `Заявка №${fixtures.receipt.number}`,
  })
  expect(api.submit).toHaveBeenCalledTimes(1)
  const body = JSON.parse(vi.mocked(api.submit).mock.calls[0]![0])
  expect(body).toMatchObject({
    kind: 'commercial',
    source: 'site',
    confirmed: true,
    consent: { version: consent.version, accepted: true },
    contact: { name: '  Synthetic Buyer  ', email: 'buyer@example.invalid', phone: '+79000000001' },
    organization_name: 'Synthetic facility',
    comment: exactComment,
  })
  expect(body.items).toEqual(
    items.map((item) => ({
      item_id: item.id,
      qty: 2,
      expected_revision: item.revision,
    })),
  )
  expect(Object.keys(body).sort()).toEqual([
    'comment',
    'confirmed',
    'consent',
    'contact',
    'items',
    'kind',
    'organization_name',
    'source',
  ])
  expect(screen.queryByLabelText('Email')).toBeNull()
  expect(screen.queryByText('buyer@example.invalid')).toBeNull()
})
it.each([
  { field: 'phone', value: '+44 1632 960123' },
  { field: 'phone', value: '+44 1632 960123  ' },
  { field: 'email', value: 'buyer@example.invalid' },
] as const)('submits a service with only $field and preserves the exact contact', async ({ field, value }) => {
  saved([service])
  const api = orders()
  render(<Harness api={api} />)
  fireEvent.change(nameField(), { target: { value: 'Synthetic Buyer' } })
  const phone = screen.getByLabelText(/^Телефон/)
  fireEvent.change(field === 'phone' ? phone : emailField(), { target: { value } })
  fireEvent.click(screen.getByRole('checkbox', { name: /Согласен на обработку/ }))
  await waitFor(() => expect((screen.getByLabelText(/^Адрес доставки/) as HTMLInputElement).disabled).toBe(true))
  enterReview()
  await approve()
  await screen.findByRole('heading', { name: `Заявка №${fixtures.receipt.number}` })
  const body = JSON.parse(vi.mocked(api.submit).mock.calls[0]![0])
  expect(body.contact).toEqual({ name: 'Synthetic Buyer', [field]: value })
  expect(body).not.toHaveProperty('organization_name')
  expect(body).not.toHaveProperty('comment')
})
it('includes the final shipping address in the exact comment shown before confirmation', async () => {
  saved([product])
  const api = orders()
  render(<Harness api={api} />)
  await fillFields()
  const address = screen.getByLabelText(/^Адрес доставки/) as HTMLInputElement
  await waitFor(() => expect(address.disabled).toBe(false))
  fireEvent.change(address, { target: { value: 'москва, улица ленина, дом' } })
  expect(address.value).toBe('г. Москва, ул. Ленина, дом')
  const comment = screen.getByLabelText(/^Комментарий/) as HTMLTextAreaElement
  expect(comment.value).toBe(exactComment)
  enterReview()
  const exact = `${exactComment}\nАдрес доставки учреждения: г. Москва, ул. Ленина, д.`
  const review = screen.getByRole('dialog')
  expect(review.querySelector('[aria-label="Данные для отправки"] .consent-text')?.textContent).toBe(exact)
  expect(comment.value).toBe(exactComment)
  await approve()
  expect(JSON.parse(vi.mocked(api.submit).mock.calls[0]![0]).comment).toBe(exact)
})
it('shows missing initial consent and validates a shipping city in the review', async () => {
  saved([product])
  const api = orders()
  render(<Harness api={api} />)
  await fillFields()
  const consentCheck = screen.getByRole('checkbox', { name: /Согласен на обработку/ })
  fireEvent.click(consentCheck)
  enterReview()
  expect(screen.getByText('Подтвердите согласие на обработку персональных данных.').getAttribute('role')).toBe('alert')
  expect(screen.queryByRole('dialog')).toBeNull()
  fireEvent.click(consentCheck)
  const city = await screen.findByRole('combobox', { name: 'Город получателя' })
  fireEvent.change(city, { target: { value: ' ' } })
  enterReview()
  const dialog = screen.getByRole('dialog')
  expect(within(dialog).getByText('Введите от 1 до 200 символов или оставьте поле пустым.')).toBeTruthy()
  await approve()
  expect(api.submit).not.toHaveBeenCalled()
})
it('requires both explicit consent and confirmation, preserving inputs on validation', async () => {
  saved()
  const api = orders()
  render(<Harness api={api} />)
  await fill()
  fireEvent.click(send())
  expect(api.submit).not.toHaveBeenCalled()
  expect(screen.getByText(consent.text)).toBeTruthy()
  expect(api.getConsent).toHaveBeenCalled()
  fireEvent.click(accept())
  fireEvent.click(send())
  expect(api.submit).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Вернуться к форме' }))
  fireEvent.change(emailField(), { target: { value: '' } })
  const phone = screen.getByLabelText(/^Телефон/)
  fireEvent.change(phone, { target: { value: '' } })
  fireEvent.click(reviewAction())
  expect(phone.getAttribute('aria-invalid')).toBe('true')
  expect(screen.getByText('Укажите email или телефон.').getAttribute('role')).toBe('alert')
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(api.submit).not.toHaveBeenCalled()
})
it('reconciles stale revisions only after explicit acceptance', async () => {
  saved()
  const api = orders()
  const catalog = {
    ...source,
    getItem: vi.fn().mockResolvedValue({
      ...product,
      revision: product.revision + 1,
      price: '0.00',
    }),
  }
  render(<Harness api={api} catalog={catalog} />)
  await screen.findByText(/Позиция изменилась:/)
  await fillFields()
  enterReview()
  expect((send() as HTMLButtonElement).disabled).toBe(true)
  expect(JSON.parse(sessionStorage.getItem(SELECTION_KEY)!)[0].revision).toBe(
    product.revision,
  )
  fireEvent.click(screen.getByRole('button', { name: 'Вернуться к форме' }))
  fireEvent.click(screen.getByRole('button', { name: /Принять обновление/ }))
  await fill()
  await approve()
  const body = JSON.parse(vi.mocked(api.submit).mock.calls[0]![0])
  expect(body.items[0].expected_revision).toBe(product.revision + 1)
})
it('blocks unavailable positions and distinguishes backend outages', async () => {
  saved()
  const api = orders()
  const catalog = {
    ...source,
    getItem: vi.fn().mockRejectedValue(new CatalogError('hidden', 404)),
  }
  render(<Harness api={api} catalog={catalog} />)
  await screen.findByText(/Её нельзя отправить/)
  await fillFields()
  enterReview()
  expect((send() as HTMLButtonElement).disabled).toBe(true)
  expect(api.submit).not.toHaveBeenCalled()
})
it.each(['catalog', 'consent'])(
  'blocks %s outage and retries real loading without fallback',
  async (resource) => {
    saved()
    const api = orders()
    const catalog = { ...source, getItem: vi.fn(source.getItem) }
    if (resource === 'consent')
      vi.mocked(api.getConsent).mockRejectedValueOnce(new Error('down'))
    else catalog.getItem.mockRejectedValueOnce(new Error('down'))
    render(<Harness api={api} catalog={catalog} />)
    await fillFields()
    enterReview()
    await screen.findByText(
      resource === 'consent'
        ? /Не удалось загрузить согласие/
        : /Каталог недоступен/,
    )
    expect((send() as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(
      screen.getByRole('button', {
        name:
          resource === 'consent'
            ? 'Повторить загрузку согласия'
            : 'Повторить загрузку каталога',
      }),
    )
    await fill()
    expect(api.submit).not.toHaveBeenCalled()
  },
)
it.each(['catalog_changed', 'consent_changed', 'validation'] as const)(
  'requires explicit review, fresh acceptance and confirmation after %s',
  async (reason) => {
    saved()
    const api = orders()
    vi.mocked(api.submit).mockResolvedValueOnce({ kind: reason })
    render(<Harness api={api} />)
    await fill()
    await approve()
    await screen.findByRole('button', { name: 'Пересмотреть заявку' })
    expect((send() as HTMLButtonElement).disabled).toBe(true)
    // Hold this review's reload until its loading state is observable. The old
    // successful resource can briefly remain rendered before useResource's
    // effect starts; approving that stale render races consent invalidation.
    const reviewedConsent =
      reason === 'consent_changed'
        ? {
            ...consent,
            version: 'effective-v2',
            text: 'Changed plain text <script>literal</script>',
          }
        : consent
    let resolveConsent!: (value: typeof consent) => void
    const reload = new Promise<typeof consent>((resolve) => {
      resolveConsent = resolve
    })
    vi.mocked(api.getPolicy).mockResolvedValue({
      ...policyFixture,
      consent_version: reviewedConsent.version,
    })
    vi.mocked(api.getConsent).mockReturnValue(reload)
    fireEvent.click(screen.getByRole('button', { name: 'Пересмотреть заявку' }))
    await waitFor(() =>
      expect((accept() as HTMLInputElement).disabled).toBe(true),
    )
    await act(async () => {
      resolveConsent(reviewedConsent)
    })
    await waitFor(() =>
      expect((send() as HTMLButtonElement).disabled).toBe(false),
    )
    expect((accept() as HTMLInputElement).checked).toBe(false)
    expect((confirm() as HTMLInputElement).checked).toBe(false)
    expect(
      (nameField() as HTMLInputElement).value,
    ).toBe('  Synthetic Buyer  ')
    if (reason === 'consent_changed')
      await screen.findByText('Changed plain text <script>literal</script>')
    await approve()
    await screen.findByRole('heading', { name: /Заявка №/ })
    expect(api.submit).toHaveBeenCalledTimes(2)
    expect(crypto.randomUUID).toHaveBeenCalledTimes(2)
    if (reason === 'consent_changed')
      expect(
        JSON.parse(vi.mocked(api.submit).mock.calls[1]![0]).consent.version,
      ).toBe('effective-v2')
  },
)
it.each(['not_found', 'idempotency_conflict'] as const)(
  'has neutral recovery and no key rotation on %s',
  async (kind) => {
    saved()
    const api = orders()
    vi.mocked(api.submit).mockResolvedValue({ kind })
    render(<Harness api={api} />)
    await fill()
    await approve()
    await screen.findByText(/Обратитесь к менеджеру/)
    expect(
      screen.queryByRole('button', { name: 'Пересмотреть заявку' }),
    ).toBeNull()
    expect(api.submit).toHaveBeenCalledTimes(1)
  },
)
it('locks inputs and double clicks, retries original request after uncertain failure', async () => {
  saved()
  const api = orders()
  vi.mocked(api.submit).mockResolvedValueOnce({ kind: 'uncertain' })
  render(<Harness api={api} />)
  await fill()
  fireEvent.click(accept())
  fireEvent.click(confirm())
  act(() => {
    fireEvent.click(send())
    fireEvent.click(send())
  })
  await screen.findByRole('button', { name: 'Повторить отправку' })
  expect(emailField().matches(':disabled')).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: 'Повторить отправку' }))
  await screen.findByRole('heading', { name: /Заявка №/ })
  expect(vi.mocked(api.submit).mock.calls[0]).toEqual(
    vi.mocked(api.submit).mock.calls[1],
  )
  expect(crypto.randomUUID).toHaveBeenCalledTimes(1)
})
it.each([200, 201] as const)(
  'renders safe receipt identically for %s, retaining null versus zero',
  async (status) => {
    saved()
    const api = orders()
    const receipt: OrderReceipt = {
      ...fixtures.receipt,
      known_subtotal: '0.00',
    }
    vi.mocked(api.submit).mockResolvedValue({
      kind: 'success',
      status,
      receipt,
    })
    render(<Harness api={api} />)
    await fill()
    await approve()
    const confirmation = within(
      await screen.findByRole('region', { name: 'Подтверждение заявки' }),
    )
    expect(confirmation.getByText('0,00 RUB')).toBeTruthy()
    expect(confirmation.getAllByText('Уточняется')).toHaveLength(3)
    expect(confirmation.getByText('Новая')).toBeTruthy()
  },
)
it.each([
  { count: 0, qty: 1, allowed: false },
  { count: 1, qty: 1, allowed: true },
  { count: 50, qty: 999, allowed: true },
  { count: 51, qty: 1, allowed: false },
])('enforces selection limits for $count positions at quantity $qty without the removed notice', async ({ count, qty, allowed }) => {
  const rows = Array.from({ length: count }, (_, i) => ({
    item_id: `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
    qty,
    revision: product.revision,
  }))
  sessionStorage.setItem(SELECTION_KEY, JSON.stringify(rows))
  const api = orders()
  render(
    <Harness
      api={api}
      catalog={{ ...source, getItem: vi.fn(async (id) => ({ ...product, id })) }}
    />,
  )
  expect(screen.queryByText(/Для заявки нужно от 1 до 50/)).toBeNull()
  await fillFields()
  enterReview()
  await waitFor(() => expect((accept() as HTMLInputElement).disabled).toBe(false))
  expect(screen.queryByText(/Для заявки нужно от 1 до 50/)).toBeNull()
  expect(JSON.parse(sessionStorage.getItem(SELECTION_KEY)!)).toEqual(rows)
  if (allowed) {
    await waitFor(() => expect((send() as HTMLButtonElement).disabled).toBe(false))
    await approve()
    await screen.findByRole('heading', { name: `Заявка №${fixtures.receipt.number}` })
    expect(JSON.parse(vi.mocked(api.submit).mock.calls[0]![0]).items).toEqual(
      rows.map(({ revision, ...row }) => ({ ...row, expected_revision: revision })),
    )
  } else {
    expect((send() as HTMLButtonElement).disabled).toBe(true)
    await approve()
    expect(api.submit).not.toHaveBeenCalled()
  }
})
it('shows unknown prices and known zero without inventing a shipping cost', async () => {
  const free = { ...product, price: '0.00' as const }
  saved([free, service])
  const api = orders()
  render(
    <Harness
      api={api}
      catalog={{
        ...source,
        getItem: vi.fn(async (id) => (id === product.id ? free : service)),
      }}
    />,
  )
  await within(screen.getByRole('region',{name:'Обзор позиций'})).findByText('Цена по запросу')
  expect(screen.getByText(/Позиций без известной цены: 1/)).toBeTruthy()
  expect(
    screen.getByText(/Стоимость доставки и общая сумма уточняются/),
  ).toBeTruthy()
  expect(screen.getByText('0,00 RUB')).toBeTruthy()
})
it('retains form and selected values across catalog navigation while pending', async () => {
  saved()
  const api = orders()
  vi.mocked(api.submit).mockResolvedValue({ kind: 'uncertain' })
  render(<CatalogPage source={source} orders={api} />)
  fireEvent.click(screen.getByRole('link', { name: 'Заявка' }))
  await fill()
  await approve()
  await screen.findByRole('button', { name: 'Повторить отправку' })
  fireEvent.click(screen.getByRole('link', { name: 'Запчасти' }))
  fireEvent.click(screen.getByRole('link', { name: 'Заявка' }))
  expect(
    (nameField() as HTMLInputElement).value,
  ).toBe('  Synthetic Buyer  ')
  expect(api.submit).toHaveBeenCalledTimes(1)
})
it('explains ambiguous reload and never starts another request', async () => {
  saved()
  sessionStorage.setItem(PENDING_KEY, '{}')
  const api = orders()
  render(<Harness api={api} />)
  await screen.findByText(/Исход предыдущей отправки неизвестен/)
  expect((reviewAction() as HTMLButtonElement).disabled).toBe(true)
  expect(api.submit).not.toHaveBeenCalled()
})
it('connects App catalog → form → real same-origin consent and POST adapters', async () => {
  saved()
  const fetcher = vi.fn(async (path: string, options?: RequestInit) => {
    if (path === '/api/v1/orders')
      return { status: 201, json: async () => fixtures.receipt }
    if (path === '/api/v1/privacy-policy') return Response.json(policyFixture)
    if (path === '/api/v1/consent-text')
      return { ok: true, json: async () => consent }
    if (path.startsWith('/api/v1/catalog/items/'))
      return { ok: true, json: async () => product }
    if (path.startsWith('/api/v1/catalog/items?'))
      return { ok: true, json: async () => fixtures.catalog_page }
    void options
    return { ok: true, json: async () => fixtures.models }
  })
  vi.stubGlobal('fetch', fetcher)
  window.history.replaceState(null, '', '/#catalog')
  render(<App />)
  await userEvent.click(screen.getByRole('link', { name: 'Заявка' }))
  await fill()
  await approve()
  await screen.findByRole('heading', { name: /Заявка №/ })
  expect(
    fetcher.mock.calls.filter(([path]) => path === '/api/v1/orders'),
  ).toHaveLength(1)
  expect(httpOrders).toBeTruthy()
})

it('shows zero service totals and no delivery city for a service-only request', async () => {
  saved([service])
  const api = orders()
  const freeService = {
    ...service,
    price_mode: 'fixed' as const,
    price: '0.00' as const,
    requires_shipping: false,
  }
  vi.mocked(api.submit).mockResolvedValue({
    kind: 'success',
    status: 201,
    receipt: {
      number: 99,
      status: 'new',
      known_subtotal: '0.00',
      items_total: '0.00',
      delivery_status: 'not_required',
      delivery_cost: '0.00',
      total_amount: '0.00',
      currency: 'RUB',
    },
  })
  render(
    <Harness
      api={api}
      catalog={{ ...source, getItem: vi.fn().mockResolvedValue(freeService) }}
    />,
  )
  await fill()
  expect(screen.queryByLabelText(/Город доставки/)).toBeNull()
  await approve()
  const receipt = within(
    await screen.findByRole('region', { name: 'Подтверждение заявки' }),
  )
  expect(receipt.getAllByText('0,00 RUB')).toHaveLength(4)
  expect(receipt.getByText('Не требуется')).toBeTruthy()
})

it('shows actual price changes after a catalog conflict before revision acceptance', async () => {
  saved()
  const api = orders()
  const catalog = { ...source, getItem: vi.fn().mockResolvedValue(product) }
  vi.mocked(api.submit).mockResolvedValueOnce({ kind: 'catalog_changed' })
  render(<Harness api={api} catalog={catalog} />)
  await fill()
  catalog.getItem.mockResolvedValue({
    ...product,
    revision: product.revision + 1,
    price: '1500.00',
  })
  await approve()
  await screen.findByText(/Цена: 1.200,00 RUB.*→ 1.500,00 RUB/)
  expect((send() as HTMLButtonElement).disabled).toBe(true)
  expect(JSON.parse(sessionStorage.getItem(SELECTION_KEY)!)[0].revision).toBe(
    product.revision,
  )
})

it.each([false, true])(
  'blocks %s support/commercial when policy is unavailable and retains fields',
  async (support) => {
    saved()
    const api = orders()
    vi.mocked(api.getPolicy).mockRejectedValue(new Error('unavailable'))
    render(
      <Harness
        api={api}
        {...(support
          ? { support: { draft: 'Synthetic description', owner: null } }
          : {})}
      />,
    )
    if (!support) { await fillFields(); enterReview() }
    await screen.findByText(/Политика недоступна или документы изменились/)
    fireEvent.change(nameField(), {
      target: { value: 'Synthetic retained' },
    })
    fireEvent.change(emailField(), {
      target: { value: 'retained@example.invalid' },
    })
    expect((send() as HTMLButtonElement).disabled).toBe(true)
    expect((accept() as HTMLInputElement).checked).toBe(false)
    expect((accept() as HTMLInputElement).disabled).toBe(true)
    expect(api.submit).not.toHaveBeenCalled()
    expect(JSON.stringify(sessionStorage)).not.toContain(
      'retained@example.invalid',
    )
    expect(JSON.stringify(localStorage)).not.toContain('Synthetic retained')
  },
)

it('renders policy and withdrawal instructions as literal text, independently of consent', async () => {
  saved()
  const api = orders()
  const attack =
    '<img src=x onerror="window.policyInjected=true"><script>unsafe()</script>'
  vi.mocked(api.getPolicy).mockResolvedValue({
    ...policyFixture,
    text: attack,
    version: 'plain-version',
    synthetic: true,
  })
  const { container } = render(<Harness api={api} />)
  await fill()
  fireEvent.click(screen.getByText('Прочитать политику и порядок обращения'))
  expect(screen.getByText(attack)).toBeTruthy()
  expect(screen.getByText(policyFixture.withdrawal_instructions)).toBeTruthy()
  expect(screen.getByText(consent.text)).toBeTruthy()
  expect(screen.getByText(/Политика не разрешает сбор реальных/)).toBeTruthy()
  expect(container.querySelector('script')).toBeNull()
  expect(container.querySelector('img[onerror]')).toBeNull()
  const link = screen.getByRole('link', { name: /Открыть политику/ })
  expect(link.getAttribute('href')).toBe('/privacy-policy')
  expect(link.getAttribute('rel')).toContain('noopener')
  expect(api.submit).not.toHaveBeenCalled()
})

it.each([false, true])(
  'refuses mixed consent/policy versions in %s support/commercial',
  async (support) => {
    saved()
    const api = orders()
    vi.mocked(api.getPolicy).mockResolvedValue({
      ...policyFixture,
      consent_version: 'different-version',
    })
    render(
      <Harness
        api={api}
        {...(support
          ? { support: { draft: 'Synthetic description', owner: null } }
          : {})}
      />,
    )
    if (!support) { await fillFields(); enterReview() }
    await screen.findByText(/Политика недоступна или документы изменились/)
    expect((send() as HTMLButtonElement).disabled).toBe(true)
    expect(api.submit).not.toHaveBeenCalled()
  },
)

it.each([false, true])(
  'requires a new consent approval after 409 and preserves %s support/commercial input',
  async (support) => {
    saved()
    const api = orders()
    vi.mocked(api.submit).mockImplementationOnce(async () => {
      vi.mocked(api.getConsent).mockResolvedValue({
        ...consent,
        version: 'next-approved',
      })
      vi.mocked(api.getPolicy).mockResolvedValue({
        ...policyFixture,
        consent_version: 'next-approved',
      })
      return { kind: 'consent_changed' }
    })
    render(
      <Harness
        api={api}
        {...(support
          ? { support: { draft: 'Synthetic support draft', owner: null } }
          : {})}
      />,
    )
    await fill()
    const user = userEvent.setup()
    const approveForActiveForm = async () => {
      const confirmation = screen.getByRole('checkbox', { name: /Подтверждаю/ })
      await user.click(accept())
      expect((accept() as HTMLInputElement).checked).toBe(true)
      await user.click(confirmation)
      expect((confirmation as HTMLInputElement).checked).toBe(true)
      await user.click(send())
    }
    await approveForActiveForm()
    await screen.findByRole('button', { name: 'Пересмотреть заявку' })
    expect(api.submit).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Пересмотреть заявку' }))
    // The refresh preserves old resource data until the new publication loads.
    // Wait for that version before approving it; a transient enabled button
    // does not prove the asynchronous consent reset has finished.
    await within(
      screen.getByRole('region', { name: 'Согласие на обработку данных' }),
    ).findByText(/next-approved/)
    await waitFor(() =>
      expect((send() as HTMLButtonElement).disabled).toBe(false),
    )
    expect((accept() as HTMLInputElement).checked).toBe(false)
    expect(
      (
        screen.getByRole('checkbox', {
          name: /Подтверждаю/,
        }) as HTMLInputElement
      ).checked,
    ).toBe(false)
    expect((emailField() as HTMLInputElement).value).toBe(
      'buyer@example.invalid',
    )
    expect(
      (
        screen.getByLabelText(
          /^(Комментарий|Описание проблемы)/,
        ) as HTMLTextAreaElement
      ).value,
    ).toBe('  exact\ncomment  ')
    expect(api.submit).toHaveBeenCalledTimes(1)
    await approveForActiveForm()
    await screen.findByRole('heading', { name: /Заявка №/ })
    const submitted = JSON.parse(vi.mocked(api.submit).mock.calls[1]![0])
    expect(submitted.consent.version).toBe('next-approved')
    expect(submitted.comment).toBe(exactComment)
  },
)

it.each([false, true])(
  'keeps %s support/commercial closed with a readable retired policy',
  async (support) => {
    saved()
    const api = orders()
    // Even a stale successful consent fetch cannot override the server's read-only policy state.
    vi.mocked(api.getPolicy).mockResolvedValue({
      ...policyFixture,
      collection_enabled: false,
    })
    render(
      <Harness
        api={api}
        {...(support
          ? { support: { draft: 'Synthetic support', owner: null } }
          : {})}
      />,
    )
    if (!support) { await fillFields(); enterReview() }
    await screen.findByText(/Приём новых обращений закрыт/)
    expect((send() as HTMLButtonElement).disabled).toBe(true)
    expect((accept() as HTMLInputElement).disabled).toBe(true)
    expect((accept() as HTMLInputElement).checked).toBe(false)
    expect(api.submit).not.toHaveBeenCalled()
  },
)

it('polishes service-only delivery message, omits empty separators in review', async () => {
  saved([service])
  const api = orders()
  render(<Harness api={api} catalog={{ ...source, getItem: vi.fn().mockResolvedValue(service) }} />)
  await screen.findByText('Итого за услуги:')
  await screen.findByText(/Для выбранных позиций доставка СДЭК не требуется/)
  await screen.findByText('Для выбранных позиций доставка не требуется.')
  fireEvent.change(screen.getByLabelText(/Контактное лицо/), { target: { value: 'Synthetic Buyer' } })
  fireEvent.change(screen.getByLabelText(/^E-mail/), { target: { value: 'buyer@example.invalid' } })
  fireEvent.click(screen.getByRole('checkbox', { name: /Согласен на обработку/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Отправить заявку' }))
  const reviewRegion = screen.getByRole('region', { name: 'Данные для отправки' })
  expect(reviewRegion.textContent).not.toContain(' · Synthetic Buyer')
  expect(reviewRegion.textContent).not.toContain(' · buyer@example.invalid')
})

it('renders support lead and clean support receipt without commercial totals', async () => {
  const api = orders()
  render(<Harness api={api} support={{ draft: 'Нужна консультация', owner: null }} />)
  await screen.findByText(/специалист свяжется с вами/)
  await fill()
  await waitFor(() => expect((accept() as HTMLInputElement).disabled).toBe(false))
  fireEvent.click(accept())
  fireEvent.click(screen.getByRole('checkbox', { name: /Подтверждаю окончательное/ }))
  fireEvent.click(send())
  const receipt = within(await screen.findByRole('region', { name: 'Подтверждение заявки' }))
  expect(receipt.getByText('ЗАЯВКА ПОЛУЧЕНА')).toBeTruthy()
  expect(receipt.queryByText('Известная часть стоимости')).toBeNull()
  expect(receipt.queryByText('0,00 RUB')).toBeNull()
})
