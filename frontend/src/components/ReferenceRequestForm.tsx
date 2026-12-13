import { useRef, useState, type FormEvent } from 'react'
import { validateForm, type FormValues } from '../state/requestForm'
import { validateReferenceForm } from '../state/referenceForm'
import { RequestPhoneInput } from './RequestPhoneInput'
import { RequestAddressInput } from './RequestAddressInput'
import { addressError, deliveryComment, finishAddress } from '../state/requestAddress'

const defaultType = 'Образовательное учреждение'
const capitalizeName = (value: string) =>
  value.replace(/(^|\s)(\p{L})/gu, (_, space: string, letter: string) => space + letter.toUpperCase())

export function ReferenceRequestForm({ values, onField, address, onAddress, addressEditable, checked, onCheck, onReview, disabled, shipping }: {
  values: FormValues
  onField: <K extends keyof FormValues>(field: K, value: FormValues[K]) => void
  disabled: boolean
  checked: boolean
  onCheck: (checked: boolean) => void
  address: string
  onAddress: (value: string) => void
  addressEditable: boolean
  onReview: (address: string) => void
  shipping: boolean
}) {
  const [type, setType] = useState(defaultType)
  const [otherType, setOtherType] = useState('')
  const [showErrors, setShowErrors] = useState(false)
  const [emailBlurred, setEmailBlurred] = useState(false)
  const other = useRef<HTMLInputElement>(null)
  const composingName = useRef(false)
  const updateName = (input: HTMLInputElement) => {
    const raw = input.value
    const next = composingName.current ? raw : capitalizeName(raw)
    if (next !== raw) {
      const start = input.selectionStart ?? raw.length
      const end = input.selectionEnd ?? start
      const direction = input.selectionDirection ?? undefined
      input.value = next
      input.setSelectionRange(capitalizeName(raw.slice(0, start)).length, capitalizeName(raw.slice(0, end)).length, direction)
    }
    onField('name', next)
  }
  const errors = validateForm({ ...values, city: '', comment: deliveryComment(values.comment, address, shipping) })
  const addressProblem = shipping ? addressError(address) : undefined
  const feedback = (field: keyof FormValues) => {
    const active = (showErrors || (field === 'email' && emailBlurred)) && (errors[field] || (field === 'phone' && errors.channel))
    return { className: active ? 'in bad' : 'in', 'aria-invalid': Boolean(active), 'aria-describedby': active ? `draft-${field}-error` : undefined }
  }
  const message = (field: keyof FormValues) => {
    const error = errors[field] || (field === 'phone' ? errors.channel : undefined)
    return (showErrors || (field === 'email' && emailBlurred)) && error
      ? <span id={`draft-${field}-error`} className={field === 'email' ? 'request-email-error' : undefined} role="alert">{error}</span> : null
  }
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setShowErrors(true)
    const form = event.currentTarget
    const control = form.querySelector<HTMLInputElement>('[name="addr"]')
    const finalAddress = addressEditable ? finishAddress(control?.value ?? address) : address
    onAddress(finalAddress)
    if (shipping && addressError(finalAddress)) {
      control?.focus()
      return
    }
    const invalid = Object.keys(validateForm({ ...values, city: '', comment: deliveryComment(values.comment, finalAddress, shipping) }))[0]
    if (invalid) {
      event.currentTarget.querySelector<HTMLElement>(`[data-request-field="${invalid === 'channel' ? 'phone' : invalid}"]`)?.focus()
      return
    }
    if (!validateReferenceForm(event.currentTarget)) return
    onReview(finalAddress)
  }
  const institutionType = type === defaultType ? '' : type === 'other' ? otherType : type
  const institutionDetails = institutionType.trim() && `Тип учреждения: ${institutionType}`

  return (
    <form className="panel form r" id="reqform" noValidate onSubmit={submit}>
      <h3>Данные учреждения</h3>
      <p className="tip request-fields-note">Укажите контактное лицо и хотя бы один канал связи: телефон или e-mail.</p>
      <div className="f2">
        <label className="f">Название учреждения<input name="org" placeholder="Например, школа или колледж" autoComplete="organization" data-request-field="organization_name" {...feedback('organization_name')} disabled={disabled} value={values.organization_name} onChange={(e) => onField('organization_name', e.target.value)} />{message('organization_name')}</label>
        <fieldset className="f choice-f">
          <legend>Тип учреждения</legend>
          <div className="choice" role="radiogroup">
            <label><input type="radio" name="type" value={defaultType} disabled={disabled} checked={type === defaultType} onChange={(e) => setType(e.target.value)} /><span>Образовательное</span></label>
            <label><input type="radio" name="type" value="Государственное учреждение" disabled={disabled} checked={type === 'Государственное учреждение'} onChange={(e) => setType(e.target.value)} /><span>Государственное</span></label>
            <label><input type="radio" name="type" value="other" disabled={disabled} checked={type === 'other'} onChange={(e) => {
              setType(e.target.value)
              requestAnimationFrame(() => other.current?.focus())
            }} /><span>Другое</span></label>
          </div>
          <input ref={other} className="in choice-other" disabled={disabled} name="type_other" placeholder="Укажите тип учреждения" aria-label="Другой тип учреждения" maxLength={100} hidden={type !== 'other'} value={otherType} onChange={(e) => setOtherType(e.target.value)} />
        </fieldset>
      </div>
      <div className="f2">
        <label className="f">Контактное лицо *<input name="fio" placeholder="Фамилия, имя, отчество" autoComplete="name" autoCapitalize="words" required data-request-field="name" {...feedback('name')} disabled={disabled} value={values.name}
          onCompositionStart={() => { composingName.current = true }}
          onCompositionEnd={event => { composingName.current = false; updateName(event.currentTarget) }}
          onChange={event => updateName(event.currentTarget)} />{message('name')}</label>
        <label className="f">Телефон<RequestPhoneInput name="phone" data-request-field="phone" {...feedback('phone')} disabled={disabled} value={values.phone} onValue={value => onField('phone', value)} />{message('phone')}</label>
      </div>
      <div className="f2">
        <label className="f"><span id="draft-email-label">E-mail</span><input type="email" name="email" aria-labelledby="draft-email-label" placeholder="name@example.ru" autoComplete="email" maxLength={254} data-request-field="email" {...feedback('email')}
          aria-describedby={emailBlurred && values.email && !errors.email ? 'draft-email-status' : feedback('email')['aria-describedby']}
          disabled={disabled} value={values.email} onBlur={() => setEmailBlurred(true)} onChange={(e) => onField('email', e.target.value)} />{message('email')}
          {emailBlurred && values.email && !errors.email && <span id="draft-email-status" className="request-email-status" role="status">Не удалось проверить существование адреса</span>}
        </label>
        <label className="f"><span id="draft-delivery-label">Адрес доставки</span>
          <RequestAddressInput className={showErrors && addressProblem ? 'in bad' : 'in'} aria-labelledby="draft-delivery-label"
            aria-invalid={Boolean(showErrors && addressProblem)} aria-describedby={showErrors && addressProblem ? 'draft-delivery-error' : undefined}
            disabled={disabled || !addressEditable} value={address} onValue={onAddress} />
          {!shipping && !addressEditable && <span className="tip">Для выбранных позиций доставка не требуется.</span>}
          {showErrors && addressProblem && <span id="draft-delivery-error" className="request-field-error" role="alert">{addressProblem}</span>}
        </label>
      </div>
      <label className="f">Комментарий<textarea name="comment" placeholder="Что случилось с прибором, какая деталь нужна" data-request-field="comment" {...feedback('comment')} disabled={disabled} value={values.comment} onChange={(e) => onField('comment', e.target.value)} />{message('comment')}</label>
      {institutionDetails && <button className="text-button" type="button" disabled={disabled || values.comment.includes(institutionDetails)} onClick={() => {
        onField('comment', [values.comment, institutionDetails].filter(Boolean).join('\n'))
      }}>Добавить сведения об учреждении в комментарий</button>}
      <label className="agree"><input type="checkbox" data-req="" disabled={disabled} checked={checked} aria-describedby={showErrors && !checked ? 'draft-consent-error' : undefined} onChange={(e) => onCheck(e.target.checked)} /><span>Согласен на обработку <a href="/privacy-policy" className="stub" target="_blank" rel="noopener noreferrer">персональных данных</a>.</span></label>
      {showErrors && !checked && <p id="draft-consent-error" role="alert">Подтвердите согласие на обработку персональных данных.</p>}
      <div><button className="btn" type="submit" disabled={disabled}>Отправить заявку</button></div>
    </form>
  )
}
