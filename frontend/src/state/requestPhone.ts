import { validPhone } from './requestForm'

export const phoneMask = '+7 (___) ___ __-__'
export const phoneDigits = (text: string) => text.replace(/[^0-9]/g, '')

export function phoneDisplay(national: string) {
  let slot = 0
  const mask = phoneMask.replace(/_/g, () => national[slot++] ?? '_')
  const firstEmpty = mask.indexOf('_')
  const input = !national ? '+7' : firstEmpty < 0 ? mask : mask.slice(0, firstEmpty)
  return { input, hint: mask.slice(input.length) }
}

export function readPhone(text: string, allowPartial = false): string | null {
  if (!text) return ''
  const raw = text.trim()
  if (allowPartial && raw === '+') return '+'
  if (!/^\+?[0-9 ()-]+$/.test(raw)) return null
  const digits = phoneDigits(raw)
  if (raw.startsWith('+') && !raw.startsWith('+7')) {
    const partial = allowPartial && text.length <= 32 && digits.length <= 15 && /^\+[0-9]/.test(text)
    return partial || validPhone(text) ? text : null
  }
  if (digits.length === 11 && /^[78]/.test(digits)) return '+7' + digits.slice(1)
  if (!raw.startsWith('+') && digits.length === 10) return '+7' + digits
  if (allowPartial && raw.startsWith('+7') && digits.length <= 11) return digits.length > 1 ? '+' + digits : ''
  if (allowPartial && !raw.startsWith('+') && digits.length > 0 && digits.length <= 10) return '+7' + digits
  return null
}
