import { useRef, useState, type FormEvent } from 'react'
import { validateForm, type FormValues } from '../state/requestForm'
import { validateReferenceForm } from '../state/referenceForm'

const defaultType = 'Образовательное учреждение'

export function ReferenceRequestForm({ values, onField, checked, onCheck, onReview, disabled, shipping }: {
  values: FormValues
  onField: <K extends keyof FormValues>(field: K, value: FormValues[K]) => void
  disabled: boolean
  checked: boolean
  onCheck: (checked: boolean) => void
  onReview: () => void
  shipping: boolean
}) {
  const [type, setType] = useState(defaultType)
  const [address, setAddress] = useState('')
  const [otherType, setOtherType] = useState('')
  const [showErrors, setShowErrors] = useState(false)
  const other = useRef<HTMLInputElement>(null)
  const errors = validateForm({ ...values, city: '' })
  const feedback = (field: keyof FormValues) => {
    const active = showErrors && (errors[field] || (field === 'phone' && errors.channel))
    return { className: active ? 'in bad' : 'in', 'aria-invalid': Boolean(active), 'aria-describedby': active ? `draft-${field}-error` : undefined }
  }
  const message = (field: keyof FormValues) => {
    const error = errors[field] || (field === 'phone' ? errors.channel : undefined)
    return showErrors && error ? <span id={`draft-${field}-error`} role="alert">{error}</span> : null
  }
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setShowErrors(true)
    const invalid = Object.keys(errors)[0]
    if (invalid) {
      event.currentTarget.querySelector<HTMLElement>(`[data-request-field="${invalid === 'channel' ? 'phone' : invalid}"]`)?.focus()
      return
    }
    if (!validateReferenceForm(event.currentTarget)) return
    onReview()
  }
  const institutionType = type === defaultType ? '' : type === 'other' ? otherType : type
  const institutionDetails = [
    institutionType.trim() && `Тип учреждения: ${institutionType}`,
    shipping && address.trim() && `Адрес доставки учреждения: ${address}`,
  ].filter(Boolean).join('\n')

  return (
    <form className="panel form r" id="reqform" noValidate onSubmit={submit}>
      <h3>Данные учреждения</h3>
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
        <label className="f">Контактное лицо *<input name="fio" placeholder="Фамилия, имя, отчество" autoComplete="name" required data-request-field="name" {...feedback('name')} disabled={disabled} value={values.name} onChange={(e) => onField('name', e.target.value)} />{message('name')}</label>
        <label className="f">Телефон или e-mail<input type="tel" name="phone" placeholder="+7 (___) ___-__-__" autoComplete="tel" inputMode="tel" maxLength={32} data-request-field="phone" {...feedback('phone')} disabled={disabled} value={values.phone} onChange={(e) => onField('phone', e.target.value)} />{message('phone')}</label>
      </div>
      <div className="f2">
        <label className="f">E-mail<input type="email" name="email" placeholder="name@example.ru" autoComplete="email" maxLength={254} data-request-field="email" {...feedback('email')} disabled={disabled} value={values.email} onChange={(e) => onField('email', e.target.value)} />{message('email')}</label>
        <label className="f">Адрес доставки<input className="in" name="addr" placeholder="Город, улица, дом" autoComplete="street-address" maxLength={300} disabled={disabled || !shipping} value={address} onChange={(e) => setAddress(e.target.value)} /></label>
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
