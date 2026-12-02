export type FormValues = {
  name: string
  email: string
  phone: string
  organization_name: string
  city: string
  comment: string
}
export const emptyForm: FormValues = {
  name: '',
  email: '',
  phone: '',
  organization_name: '',
  city: '',
  comment: '',
}
const length = (value: string) => [...value].length
export function validPhone(value: string) {
  const digits = value.replace(/[^0-9]/g, '').length
  return length(value) <= 32 && /^\+?[0-9][0-9 ()-]*$/.test(value) && digits >= 7 && digits <= 15
}
const atom = "[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
const quotedLocal = /"(?:[\x21\x23-\x5b\x5d-\x7e]|\\[\x21-\x7e])*"/
const mailbox = new RegExp(`^(?:${atom}(?:\\.${atom})*|${quotedLocal.source})`)
const domainLabel = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/

function skipMailComments(value: string, offset: number) {
  while (value[offset] === '(') {
    let depth = 1
    for (offset++; offset < value.length && depth; offset++) {
      if (value[offset] === '\\') offset++
      else if (value[offset] === '(') depth++
      else if (value[offset] === ')') depth--
    }
    if (depth !== 0) return -1
  }
  return offset
}

export function validEmail(value: string) {
  if (length(value) > 254 || !/^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/.test(value)) return false
  const [local = '', domain = ''] = value.split('@')
  if (length(local) > 64 || /[\x00-\x20\x7f]/.test(local)) return false
  const start = skipMailComments(local, 0)
  const core = start >= 0 ? mailbox.exec(local.slice(start))?.[0] : undefined
  if (!core || skipMailComments(local, start + core.length) !== local.length) return false
  if (/^[\x00-\x7f]+$/.test(domain)) return domain.split('.').every(label => domainLabel.test(label))
  if (/[%:/\\?#\[\]]/.test(domain)) return false
  try {
    return new URL(`https://${domain}/`).hostname.split('.').every(label => domainLabel.test(label))
  } catch {
    return false
  }
}

export function validateForm(
  v: FormValues,
  support = false,
): Partial<Record<keyof FormValues | 'channel', string>> {
  const errors: ReturnType<typeof validateForm> = {}
  if (!v.name.trim() || length(v.name) > 200)
    errors.name = 'Укажите имя: от 1 до 200 символов.'
  if (!v.email && !v.phone) errors.channel = 'Укажите email или телефон.'
  if (v.email && !validEmail(v.email))
    errors.email = 'Введите корректный адрес электронной почты'
  if (v.phone && !validPhone(v.phone))
    errors.phone =
      'Телефон: 7–15 цифр, можно +, пробелы, скобки и дефисы; до 32 символов.'
  if (!support && v.phone.startsWith('+7') && v.phone.replace(/\D/g, '').length !== 11)
    errors.phone = 'Введите десять цифр после +7.'
  for (const key of ['organization_name', 'city'] as const)
    if (v[key] && (!v[key].trim() || length(v[key]) > 200))
      errors[key] = 'Введите от 1 до 200 символов или оставьте поле пустым.'
  if (length(v.comment) > 2000)
    errors.comment = 'Комментарий: не более 2000 символов.'
  if (support && !v.comment.trim())
    errors.comment = 'Опишите проблему: от 1 до 2000 символов.'
  return errors
}
