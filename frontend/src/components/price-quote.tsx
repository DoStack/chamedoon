import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import type { PriceQuote as PriceQuoteData } from '@/api/types'
import { publicFetch, unwrap } from '@/lib/api'
import { currency, fa } from '@/lib/format'
import { t } from '@/lib/locale'
import { amount, currencyOf, priceOk, typeFields, type Draft } from '@/lib/post-draft'
import { track } from '@/lib/report'

// «سنجش قیمت» while posting: how the typed price compares with similar listings around the chosen neighbourhood
// (backend GET public/price-quote/, home/pricing.py). Informational only: it never blocks or changes the post.

function useDebounced<T>(value: T, ms: number) {
  const [out, setOut] = useState(value)
  useEffect(() => {
    const timer = window.setTimeout(() => setOut(value), ms)
    return () => window.clearTimeout(timer)
  }, [value, ms])
  return out
}

export function quoteParams(draft: Draft): URLSearchParams | null {
  const price = amount(draft.price)
  if (!draft.city?.slug || !draft.homeType || price == null || !priceOk(draft.price)) return null
  const fields = typeFields(draft.homeType)
  const params = new URLSearchParams({ country: draft.city.country, city: draft.city.slug, type: fields.property_type, price: String(price), period: draft.pricePeriod })
  if (fields.rooms != null) params.set('rooms', String(fields.rooms))
  if (draft.areaId != null) params.set('area_id', String(draft.areaId))
  if (draft.furnished !== 'unknown') params.set('furnished', draft.furnished)
  if (draft.bills !== 'unknown') params.set('bills', draft.bills)
  const size = amount(draft.size)
  if (size && size >= 1 && size <= 2000) params.set('size', String(Math.round(size)))
  if (draft.priceBasis !== 'unknown') params.set('basis', draft.priceBasis)
  if (draft.rentalMode) params.set('mode', draft.rentalMode)
  return params
}

export function quoteLine(quote: NonNullable<PriceQuoteData['quote']>) {
  const where = quote.area_fa ? t('در {area}', { area: quote.area_fa }) : t('توی این شهر')
  if (Math.abs(quote.diff_pct) < 3) return t('قیمتتون تقریباً با میانگین مشابه‌ها {where} یکیه', { where })
  const n = fa(Math.abs(quote.diff_pct))
  return quote.diff_pct > 0 ? t('قیمتتون {n}٪ از میانگین مشابه‌ها {where} بالاتره', { n, where }) : t('قیمتتون {n}٪ از میانگین مشابه‌ها {where} پایین‌تره', { n, where })
}

export function PriceQuote({ draft }: { draft: Draft }) {
  const params = useDebounced(quoteParams(draft)?.toString() ?? '', 600)
  const query = useQuery({
    queryKey: ['price-quote', params],
    enabled: Boolean(params),
    retry: false,
    staleTime: 300_000,
    queryFn: () => unwrap(publicFetch<PriceQuoteData>(`/api/v1/public/price-quote/?${params}`, { timeoutMs: 8_000 })),
  })
  const quote = params ? query.data?.quote : null
  const shown = useRef('')
  useEffect(() => {
    if (quote && shown.current !== params) {
      shown.current = params
      track('price_quote_shown', { label: quote.label, scope: quote.scope ?? 'metro', diff: quote.diff_pct })
    }
  }, [quote, params])
  if (!quote) return null
  const unit = currency(currencyOf(draft.city?.country))
  return (
    <div className="animate-in fade-in rounded-xl border bg-secondary/40 px-3 py-2 text-[13px] leading-5 duration-200 motion-reduce:animate-none" role="status" data-testid="price-quote" data-label={quote.label}>
      <div className="font-bold">📊 {quoteLine(quote)}</div>
      <div>
        {t('بازه‌ی منصفانه')}:{' '}
        <b className="tabular-nums">
          {fa(quote.lo)} {t('تا')} {fa(quote.hi)}
        </b>{' '}
        <bdi dir="ltr">{unit}</bdi>
      </div>
      <div className="text-xs text-muted-foreground">{t('فقط جهت اطلاع؛ هر قیمتی بخواید می‌تونید بذارید.')}</div>
    </div>
  )
}
