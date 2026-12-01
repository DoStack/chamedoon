import { describe, expect, it } from 'vitest'
import { newDraft } from '@/lib/post-draft'
import { readView, writeView } from '@/lib/listing-view'
import { quoteLine, quoteParams } from './price-quote'

const city = { country: 'CA', city: 'Toronto', slug: 'toronto', name_fa: 'تورنتو' }
const quote = { label: 'high' as const, typical: 2000, lo: 1700, hi: 2300, min: 1200, max: 2800, pct: 80, n: 30, scope: 'area' as const, diff_pct: 12, area_fa: 'نورث یورک' }

describe('price quote while posting', () => {
  it('asks only once type, city and a price are there', () => {
    const draft = newDraft('offer', city)
    expect(quoteParams(draft)).toBeNull()
    const ready = { ...draft, homeType: 'b2' as const, price: '۲٬۳۰۰', areaId: 11 }
    const params = quoteParams(ready)!
    expect(params.get('type')).toBe('apartment')
    expect(params.get('rooms')).toBe('2')
    expect(params.get('price')).toBe('2300')
    expect(params.get('area_id')).toBe('11')
    expect(params.get('city')).toBe('toronto')
  })

  it('says above, below or about the same, with the neighbourhood', () => {
    expect(quoteLine(quote)).toBe('قیمتتون ۱۲٪ از میانگین مشابه‌ها در نورث یورک بالاتره')
    expect(quoteLine({ ...quote, diff_pct: -8, area_fa: '' })).toBe('قیمتتون ۸٪ از میانگین مشابه‌ها توی این شهر پایین‌تره')
    expect(quoteLine({ ...quote, diff_pct: 2 })).toBe('قیمتتون تقریباً با میانگین مشابه‌ها در نورث یورک یکیه')
  })
})

describe('deal filter on the URL', () => {
  it('keeps known labels only and round-trips', () => {
    const view = readView(new URLSearchParams('deal=low&deal=bogus&deal=fair'))
    expect(view.deal).toEqual(['low', 'fair'])
    expect(writeView(new URLSearchParams('city=toronto'), view).toString()).toBe('city=toronto&deal=low&deal=fair')
  })
})
