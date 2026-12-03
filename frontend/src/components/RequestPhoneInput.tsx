import { useEffect, useRef, type ComponentProps } from 'react'
import { phoneDigits, phoneDisplay, readPhone } from '../state/requestPhone'

export function RequestPhoneInput({ value, onValue, ...props }: Omit<ComponentProps<'input'>, 'onChange' | 'value'> & {
  value: string
  onValue: (value: string) => void
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const skippedLeadingSeven = useRef(false)
  const foreign = Boolean(value && !value.startsWith('+7'))
  const national = foreign ? '' : phoneDigits(value.slice(2))
  const display = foreign ? { input: value, hint: '' } : phoneDisplay(national)

  useEffect(() => {
    if (!value) skippedLeadingSeven.current = false
  }, [value])

  const skipLeadingSeven = (event: InputEvent) => {
    if (foreign || national || skippedLeadingSeven.current || event.isComposing || event.inputType !== 'insertText' || event.data !== '7') return false
    skippedLeadingSeven.current = true
    return true
  }

  const startExplicitNumber = (input: HTMLInputElement) => {
    input.value = '+'
    input.setSelectionRange(1, 1)
    skippedLeadingSeven.current = false
    onValue('+')
  }

  const selection = (input: HTMLInputElement) => {
    const toDigit = (position: number) => phoneDigits(display.input.slice(2, Math.max(2, position))).length
    return [toDigit(input.selectionStart ?? display.input.length), toDigit(input.selectionEnd ?? display.input.length)] as const
  }
  const write = (input: HTMLInputElement, digits: string, caret: number) => {
    input.value = phoneDisplay(digits).input
    const position = Math.min(input.value.length, phoneDisplay(digits.slice(0, caret)).input.length)
    input.setSelectionRange(position, position)
    onValue(digits ? '+7' + digits : '')
  }
  const replace = (input: HTMLInputElement, inserted: string, direction?: 'backward' | 'forward') => {
    let [start, end] = selection(input)
    if (input.selectionStart === input.selectionEnd) {
      if (direction === 'backward') start = Math.max(0, start - 1)
      if (direction === 'forward') end = Math.min(national.length, end + 1)
    }
    const result = national.slice(0, start) + inserted + national.slice(end)
    if (result.length <= 10) write(input, result, start + inserted.length)
  }

  // React's beforeinput fallback does not expose every native deletion event.
  useEffect(() => {
    const input = inputRef.current
    if (!input || foreign) return
    const edit = (event: InputEvent) => {
      if (!event.cancelable || event.isComposing || event.inputType === 'insertReplacementText') return
      if (event.inputType === 'insertText') {
        event.preventDefault()
        const allSelected = input.selectionStart === 0 && input.selectionEnd === input.value.length
        if (event.data === '+' && (!national || allSelected)) {
          startExplicitNumber(input)
          return
        }
        if (skipLeadingSeven(event)) return
        if (event.data && /^[0-9]+$/.test(event.data)) replace(input, event.data)
      } else if (event.inputType === 'deleteContentBackward' || event.inputType === 'deleteContentForward') {
        event.preventDefault()
        if (input.selectionStart === 0 && input.selectionEnd === input.value.length) skippedLeadingSeven.current = false
        replace(input, '', event.inputType === 'deleteContentBackward' ? 'backward' : 'forward')
      }
    }
    input.addEventListener('beforeinput', edit)
    return () => input.removeEventListener('beforeinput', edit)
  })

  return <span className="request-phone">
    <input {...props} ref={inputRef} type="tel" inputMode="tel" autoComplete="tel" value={display.input}
      onChange={event => {
        const input = event.currentTarget
        const raw = input.value
        const start = input.selectionStart ?? raw.length
        const native = event.nativeEvent as InputEvent
        if (!raw) skippedLeadingSeven.current = false
        if (!foreign && native.inputType === 'insertText' && native.data === '+' && !native.isComposing && (!national || raw === '+')) {
          startExplicitNumber(input)
          return
        }
        if (value === '+' && raw === '+7') {
          // The country code is explicit, so the first national digit is significant.
          skippedLeadingSeven.current = true
          onValue(raw)
          return
        }
        const next = skipLeadingSeven(native) ? null : readPhone(raw, true)
        if (next === null) {
          input.value = display.input
          const position = Math.min(start, display.input.length)
          input.setSelectionRange(position, position)
          return
        }
        if (next && !next.startsWith('+7')) onValue(next)
        else write(input, next.slice(2), start === raw.length ? Math.max(0, next.length - 2) : phoneDigits(raw.slice(2, start)).length)
      }}
      onPaste={event => {
        const raw = event.clipboardData.getData('text')
        if (!raw) return
        event.preventDefault()
        const input = event.currentTarget
        const whole = readPhone(raw)
        if (whole?.startsWith('+7')) write(input, whole.slice(2), 10)
        else if (whole) onValue(whole)
        else if (!foreign && /^[0-9]{1,9}$/.test(raw)) replace(input, raw)
      }} />
    {display.hint && <span className="request-phone-template" aria-hidden="true">
      <span className="request-phone-spacer">{display.input}</span>{display.hint}
    </span>}
  </span>
}
