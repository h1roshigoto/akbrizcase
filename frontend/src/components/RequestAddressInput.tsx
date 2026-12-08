import { useRef, type ComponentProps } from 'react'
import { addressLimit, addressPlaceholder, finishAddress, formatAddress } from '../state/requestAddress'

export function RequestAddressInput({ value, onValue, ...props }: Omit<ComponentProps<'input'>, 'onChange' | 'value'> & {
  value: string
  onValue: (value: string) => void
}) {
  const automaticCity = useRef(false)
  const composition = useRef<string | null>(null)
  const adjusting = useRef(false)
  const blurEdit = useRef<{ before: string; after: string; caret: number; undone: boolean } | null>(null)
  const update = (input: HTMLInputElement, previous: string, event?: InputEvent) => {
    const raw = input.value
    const start = input.selectionStart ?? raw.length
    const end = input.selectionEnd ?? start
    const selectionDirection = input.selectionDirection ?? undefined
    const whole = event?.inputType === 'insertFromPaste' || event?.inputType === 'insertReplacementText'
    // A replacement is a new entry only when the previous address was empty.
    const next = formatAddress({
      previous, value: raw, start, end, automaticCity: automaticCity.current,
      finish: whole,
      deletion: event?.inputType ? event.inputType.startsWith('delete') : raw.length < previous.length,
    })
    automaticCity.current = next.automaticCity
    if (next.value !== raw) {
      // Use the focused editor's replacement so Chromium can undo formatting.
      // The DOM assignment is a fallback for engines without the edit command.
      if (document.activeElement === input && !composition.current) {
        let left = 0
        let right = 0
        while (left < raw.length && raw[left] === next.value[left]) left++
        while (right < Math.min(raw.length, next.value.length) - left &&
          raw[raw.length - right - 1] === next.value[next.value.length - right - 1]) right++
        const replacement = next.value.slice(left, next.value.length - right)
        adjusting.current = true
        try {
          input.setSelectionRange(left, raw.length - right)
          if (replacement) document.execCommand('insertText', false, replacement)
          else document.execCommand('delete')
        } finally {
          adjusting.current = false
        }
      }
      if (input.value !== next.value) input.value = next.value
      input.setSelectionRange(next.start, next.end, selectionDirection)
    }
    onValue(next.value)
  }
  return <input {...props} type="text" name="addr" autoComplete="street-address" placeholder={addressPlaceholder}
    maxLength={addressLimit} value={value}
    onCompositionStart={() => { composition.current = value }}
    onCompositionEnd={event => {
      const previous = composition.current ?? value
      composition.current = null
      update(event.currentTarget, previous)
    }}
    onKeyDown={event => {
      const recent = blurEdit.current
      if (!recent || !(event.ctrlKey || event.metaKey) || event.altKey) return
      const key = event.key.toLowerCase()
      const redo = key === 'y' || (key === 'z' && event.shiftKey)
      const input = event.currentTarget
      if ((!redo && key !== 'z') || redo !== recent.undone || input.value !== (redo ? recent.before : recent.after)) return
      event.preventDefault()
      const next = redo ? recent.after : recent.before
      recent.undone = !redo
      input.value = next
      const caret = redo ? next.length : recent.caret
      input.setSelectionRange(caret, caret)
      onValue(next)
    }}
    onChange={event => {
      if (adjusting.current) return
      blurEdit.current = null
      const native = event.nativeEvent as InputEvent
      if (composition.current !== null || native.isComposing || native.inputType === 'historyUndo' || native.inputType === 'historyRedo')
        onValue(event.currentTarget.value)
      else update(event.currentTarget, value, native)
    }}
    onBlur={event => {
      if (composition.current !== null) return
      const input = event.currentTarget
      const before = input.value
      const after = finishAddress(before)
      if (after !== before) blurEdit.current = { before, after, caret: input.selectionEnd ?? before.length, undone: false }
      onValue(after)
    }} />
}
