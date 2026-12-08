export const addressPlaceholder = 'Город, улица, дом'
export const addressLimit = 300

type AddressEdit = {
  previous: string
  value: string
  start: number
  end: number
  automaticCity: boolean
  finish?: boolean
  deletion?: boolean
}

const city = /^г\./iu
const locality = /^(?:(?:г|с|п|пос|дер|д|ст|ст-ца)\.|(?:село|пос[её]лок|деревня|станица)(?=\s))/iu
const redundantCity = /^((г\.\s*)?город)(?![\p{L}\p{M}\p{N}\p{Pc}\p{Pd}'’])\.?\s*/iu
const word = /(?<![\p{L}\p{M}\p{N}\p{Pc}\p{Pd}'’])(улица|дом)(?![\p{L}\p{M}\p{N}\p{Pc}\p{Pd}'’])\.?/giu

export function formatAddress(edit: AddressEdit) {
  const { previous, finish, deletion } = edit
  let { value, start, end, automaticCity } = edit
  if (!value || (deletion && automaticCity && /^г\.(?:\s*)$/iu.test(value)))
    return { value: '', start: 0, end: 0, automaticCity: false }

  let from = 0
  let to = value.length
  while (from < to && value[from] === previous[from]) from++
  let remaining = previous.length
  while (to > from && remaining > from && value[to - 1] === previous[remaining - 1]) {
    to--
    remaining--
  }
  const apply = (index: number, original: string, replacement: string) => {
    const last = index + original.length
    const position = (point: number) => point <= index ? point
      : point >= last ? point + replacement.length - original.length
        : index + Math.min(point - index, replacement.length)
    start = position(start)
    end = position(end)
    from = position(from)
    to = position(to)
    value = value.slice(0, index) + replacement + value.slice(last)
  }
  const rewrite = (pattern: RegExp, convert: (match: RegExpMatchArray, last: number) => string | undefined) => {
    for (const match of [...value.matchAll(pattern)].reverse()) {
      const index = match.index!
      const last = index + match[0].length
      const touched = index <= to && last + 1 >= from
      if (!touched) continue
      const replacement = convert(match, last)
      if (replacement !== undefined && replacement !== match[0]) apply(index, match[0], replacement)
    }
  }

  if (!previous.trim() && value.trim() && !locality.test(value.trimStart())) {
    const prefix = 'г. '
    value = prefix + value
    start += prefix.length
    end += prefix.length
    to += prefix.length
    automaticCity = true
  }
  if (!city.test(value)) automaticCity = false
  if (automaticCity && /^г\.\s+г\./iu.test(value)) {
    rewrite(/^г\.\s+г\./giu, () => 'г.')
    automaticCity = false
  }
  rewrite(word, match => {
    const boundary = match.index! + match[1]!.length
    const enteredBoundary = boundary < value.length && boundary >= from && boundary < to
    if (deletion || (!finish && !enteredBoundary)) return
    return match[1]!.toLowerCase() === 'улица' ? 'ул.' : 'д.'
  })
  rewrite(/(?<![\p{L}\p{M}\p{N}\p{Pc}\p{Pd}'’])(г|ул|д)\.{2,}/giu, match => match[1] + '.')
  rewrite(/(?<![\p{L}\p{M}\p{N}\p{Pc}\p{Pd}'’])(г|ул|д)\.(?:\s+\1\.)+/giu, match => match[1] + '.')
  if (!deletion)
    rewrite(/(?<![\p{L}\p{M}\p{N}\p{Pc}\p{Pd}'’])(г|ул|д)\.(?=[\p{L}\p{N}])/giu, match => match[0] + ' ')
  const redundant = redundantCity.exec(value)
  if (redundant && !deletion) {
    const boundary = redundant[1]!.length
    const enteredBoundary = boundary >= from && boundary < to
    const hasPrefix = Boolean(redundant[2])
    const previousMarker = redundantCity.exec(previous)
    const keptBareMarker = !hasPrefix && previousMarker && !previousMarker[2] && from >= boundary
    const finishLeadingWord = previous === edit.value ? hasPrefix : from <= redundant[0].length
    if (!keptBareMarker && (enteredBoundary || (finish && finishLeadingWord))) {
      const suffix = value.slice(redundant[0].length)
      const prefix = /^[,;:]/u.test(suffix) ? 'г.' : 'г. '
      apply(0, redundant[0], prefix)
      if (!hasPrefix) automaticCity = true
      const initial = /^[\s\p{P}]*(\p{L})/u.exec(suffix)
      if (initial) {
        const letter = initial[1]!
        apply(prefix.length + initial[0].length - letter.length, letter, letter.toUpperCase())
      }
    }
  }
  if (!deletion && previous === 'г. ' && /^г\.\s{2,}$/u.test(value)) apply(0, value, 'г. ')
  rewrite(/(^г\.[\s\p{P}]*|(?<![\p{L}\p{M}\p{N}\p{Pc}\p{Pd}'’])ул\.\s*)(\p{L})/giu,
    match => match[1] + match[2]!.toUpperCase())
  return { value, start, end, automaticCity }
}

export function finishAddress(value: string) {
  return formatAddress({ value, previous: value, start: value.length, end: value.length, automaticCity: false, finish: true }).value
}

export function addressError(value: string) {
  if (value && (!value.trim() || /^г\.[\s\p{P}\p{S}]*$/iu.test(value))) return 'Введите адрес доставки или оставьте поле пустым.'
  if (value.length > addressLimit) return 'Адрес доставки должен содержать не более 300 символов.'
}

export function deliveryComment(comment: string, address: string, shipping: boolean) {
  if (!shipping || !address.trim()) return comment
  const line = 'Адрес доставки учреждения: ' + address
  return comment.split('\n').includes(line) ? comment : [comment, line].filter(Boolean).join('\n')
}
