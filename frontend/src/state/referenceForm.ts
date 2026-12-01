import { validPhone } from './requestForm'

export function validateReferenceForm(form: HTMLFormElement) {
  let first: HTMLElement | undefined
  for (const field of form.querySelectorAll<HTMLInputElement>('[data-req]')) {
    const filled = field.type === 'checkbox' ? field.checked : Boolean(field.value.trim())
    const valid = filled &&
      (field.type !== 'tel' || validPhone(field.value)) &&
      (field.type !== 'email' || /^\S+@\S+\.\S+$/.test(field.value))
    field.classList.toggle('bad', !valid)
    field.setAttribute('aria-invalid', String(!valid))
    if (!valid) first ??= field
  }
  first?.focus()
  return !first
}
