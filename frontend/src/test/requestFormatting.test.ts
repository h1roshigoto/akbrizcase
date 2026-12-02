import { describe, expect, it } from 'vitest'
import { phoneDisplay, readPhone } from '../state/requestPhone'
import { addressError, deliveryComment, finishAddress, formatAddress } from '../state/requestAddress'

describe('phone masking and canonical values', () => {
  it.each([
    ['', '+7 (___) ___ __-__'], ['9', '+7 (9__) ___ __-__'], ['99', '+7 (99_) ___ __-__'],
    ['999', '+7 (999) ___ __-__'], ['9991', '+7 (999) 1__ __-__'], ['99912', '+7 (999) 12_ __-__'],
    ['999123', '+7 (999) 123 __-__'], ['9991234', '+7 (999) 123 4_-__'],
    ['99912345', '+7 (999) 123 45-__'], ['999123456', '+7 (999) 123 45-6_'],
    ['9991234567', '+7 (999) 123 45-67'],
  ])('shows the remaining slots for %s', (national, expected) => {
    const { input, hint } = phoneDisplay(national)
    expect(input + hint).toBe(expected)
    expect(input).not.toContain('_')
  })

  it.each(['9991234567', '79991234567', '+79991234567', '+7 (999) 123 45-67', '89991234567', '8 (999) 123-45-67'])('accepts a full paste %s', text => {
    expect(readPhone(text)).toBe('+79991234567')
  })

  it.each(['+799912345678', '+7(999)1234567 доб. 2', '999a1234567', '+44 12', '+7 (___) ___ __-__'])('rejects invalid full paste %s', text => {
    expect(readPhone(text)).toBeNull()
  })

  it('distinguishes national first digits from a country code and preserves valid foreign contacts', () => {
    expect(readPhone('7999123456')).toBe('+77999123456')
    expect(readPhone('8999123456')).toBe('+78999123456')
    expect(readPhone('+44 1632 960123  ')).toBe('+44 1632 960123  ')
  })

  it('keeps explicit international typing separate from complete paste', () => {
    expect(readPhone('+', true)).toBe('+')
    expect(readPhone('+44', true)).toBe('+44')
    expect(readPhone('+44')).toBeNull()
    expect(readPhone('+44 1632 960123', true)).toBe('+44 1632 960123')
    expect(readPhone('+44 12345678901234', true)).toBeNull()
  })
})

const edit = (value: string, previous = '', finish = true) => formatAddress({
  value, previous, start: value.length, end: value.length, automaticCity: false, finish,
})

describe('free-text delivery address', () => {
  it.each([
    ['москва, улица ленина, дом 15', 'г. Москва, ул. Ленина, д. 15'],
    ['москва улица ленина дом 15', 'г. Москва ул. Ленина д. 15'],
    ['казань, УЛИЦА баумана, ДОМ 7, квартира 10', 'г. Казань, ул. Баумана, д. 7, квартира 10'],
    ['г. Москва, ул. Ленина, д. 15', 'г. Москва, ул. Ленина, д. 15'],
    ['москва, проспект Мира, дом 15', 'г. Москва, проспект Мира, д. 15'],
    ['домодедово, улица ленина, дом 15', 'г. Домодедово, ул. Ленина, д. 15'],
    ['Ростов-на-Дону, ул. большая Садовая, дом 15/2 к. 2 стр. 1', 'г. Ростов-на-Дону, ул. Большая Садовая, д. 15/2 к. 2 стр. 1'],
    ['с. Синтетическое,, улица.липовая, дом. 15А, корп. 2', 'с. Синтетическое,, ул. Липовая, д. 15А, корп. 2'],
    ['село Новое, переулок Тестовый, домофон, Домовой, из-дом, улицаев', 'село Новое, переулок Тестовый, домофон, Домовой, из-дом, улицаев'],
    ['г. г. г.москва, ул. ул. ул. ленина, д. д. д. 15', 'г. Москва, ул. Ленина, д. 15'],
    ['город москва', 'г. Москва'],
    ['Город Москва', 'г. Москва'],
    ['ГОРОД  казань', 'г. Казань'],
    ['г. город ростов-на-Дону', 'г. Ростов-на-Дону'],
    ['город москва, улица старый Город, дом 15', 'г. Москва, ул. Старый Город, д. 15'],
    ['город, москва, дом 15', 'г., Москва, д. 15'],
    ['город (москва)', 'г. (Москва)'],
    ['городец', 'г. Городец'],
    ['городище', 'г. Городище'],
    ['городовиковск', 'г. Городовиковск'],
    ['город-спутник', 'г. Город-спутник'],
  ])('normalizes %s without splitting the address', (address, expected) => {
    expect(edit(address).value).toBe(expected)
    expect(finishAddress(expected)).toBe(expected)
  })

  it('leaves unfinished words, preserves explicit edits and finishes an address on submit', () => {
    expect(edit('дом', 'до', false).value).toBe('дом')
    expect(edit('Домодедово', 'Дом', false).value).toBe('Домодедово')
    expect(finishAddress('г. Москва, улица')).toBe('г. Москва, ул.')
    expect(edit('Москва, ул. Ленина', 'г. Москва, ул. Ленина', false).value).toBe('Москва, ул. Ленина')
    expect(edit('г. Москва,  улица ленина, домофон', 'г. Москва,  улица ленина, домофо', false).value)
      .toBe('г. Москва,  улица ленина, домофон')
    expect(edit('г. Новая Москва, дом', 'г. Москва, дом').value).toBe('г. Новая Москва, дом')
    expect(edit('г. Москва, дом, кв. 6', 'г. Москва, до, кв. 6', false).value).toBe('г. Москва, дом, кв. 6')
    expect(edit('г. Москва, дом., кв. 6', 'г. Москва, дом, кв. 6', false).value).toBe('г. Москва, д., кв. 6')
    expect(formatAddress({ previous:'г. Москва, дома, кв. 6', value:'г. Москва, дом, кв. 6',
      start:14, end:14, automaticCity:false, deletion:true }).value).toBe('г. Москва, дом, кв. 6')
  })

  it('keeps the address optional and includes it only for delivery', () => {
    expect(addressError('')).toBeUndefined()
    expect(addressError('г. ')).toBeTruthy()
    expect(deliveryComment('старая строка  ', '', true)).toBe('старая строка  ')
    expect(deliveryComment('старая строка  ', 'г. Москва', false)).toBe('старая строка  ')
    expect(deliveryComment('старая строка  ', 'г. Москва', true)).toBe('старая строка  \nАдрес доставки учреждения: г. Москва')
  })

  it('removes only the completed leading city word and retains manual prefix deletion', () => {
    expect(edit('г. Город', 'г. Горо', false).value).toBe('г. Город')
    expect(edit('г. Город ', 'г. Город', false)).toMatchObject({value:'г. ', start:3, end:3})
    expect(edit('город казань', 'г. Москва').value).toBe('г. Казань')
    expect(edit('Город, Москва', 'Город Москва', false).value).toBe('Город, Москва')
    expect(edit('г., м', 'г., ', false).value).toBe('г., М')
    expect(edit('г.  ', 'г. ', false).value).toBe('г. ')
    expect(addressError('г.,')).toBeTruthy()
    expect(addressError('г. …')).toBeTruthy()
    expect(finishAddress('г. Город')).toBe('г. ')
    expect(finishAddress('г. Город москва')).toBe('г. Москва')
    expect(finishAddress('Город Москва')).toBe('Город Москва')
  })
})
