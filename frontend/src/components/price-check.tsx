import { ChevronDown } from 'lucide-react'
import { useState } from 'react'
import type { Card as CardData } from '@/api/types'
import { currency, fa } from '@/lib/format'
import { areaNames } from '@/lib/listing-view'
import { t } from '@/lib/locale'
import { track } from '@/lib/report'
import { cn } from '@/lib/utils'
import { PriceTag, type PriceCheckData } from '@/components/price-tag'

// «سنجش قیمت»: where the asking price sits among similar listings (backend home/pricing.py).
// Numbers and colours carry it; words only in the tag and in the opened details.

// Scale geometry, cheapest at the start (right in RTL).
export function scale(check: PriceCheckData, price: number) {
  const low = Math.min(check.min, price)
  const high = Math.max(check.max, price)
  const pad = (high - low) * 0.06
  const a = low - pad
  const b = high + pad
  const at = (value: number) => Math.min(100, Math.max(0, ((value - a) / (b - a)) * 100))
  return { at, min: at(check.min), lo: at(check.lo), hi: at(check.hi), price: at(price) }
}

function Scale({ check, price }: { check: PriceCheckData; price: number }) {
  const s = scale(check, price)
  const seg = (from: number, to: number, className: string) => (
    <div className={cn('absolute inset-y-0', className)} style={{ insetInlineStart: `${from}%`, width: `${Math.max(0, to - from)}%` }} />
  )
  return (
    <div className="relative min-w-0 flex-1 pt-5 pb-4" data-testid="price-scale">
      <div className="relative h-1.5 overflow-hidden rounded-full bg-secondary">
        {seg(0, s.min, 'bg-no/45')}
        {seg(s.min, s.lo, 'bg-ok/55')}
        {seg(s.lo, s.hi, 'bg-foreground/15')}
        {seg(s.hi, 100, 'bg-amber-500/55')}
      </div>
      <div className="absolute top-0 -translate-x-1/2 rtl:translate-x-1/2" style={{ insetInlineStart: `${s.price}%` }} data-testid="price-pin">
        <div className="rounded-md bg-foreground px-1.5 text-[11px] leading-[18px] font-bold text-background tabular-nums">{fa(price)}</div>
        <div className="mx-auto h-[13px] w-0.5 bg-foreground" />
      </div>
      {[check.lo, check.hi].map((value, i) => (
        <span key={i} className="absolute bottom-0 -translate-x-1/2 text-[10.5px] leading-3 text-muted-foreground tabular-nums rtl:translate-x-1/2" style={{ insetInlineStart: `${i ? s.hi : s.lo}%` }}>
          {fa(value)}
        </span>
      ))}
    </div>
  )
}

export default function PriceCheck({ listing }: { listing: CardData }) {
  const [open, setOpen] = useState(false)
  const check = listing.price_check
  const price = listing.price_monthly
  if (!check || price == null) return null
  const unit = currency(listing.price_currency)
  const cheaper = 100 - check.pct
  const place = areaNames(listing)[0] ?? ''
  return (
    <section className="rounded-xl border px-3 py-1.5" data-testid="price-check">
      <div className="flex items-center gap-3">
        <PriceTag check={check} />
        <Scale check={check} price={Math.round(price)} />
        <button
          type="button"
          className="-me-1.5 grid size-8 flex-none place-items-center rounded-full text-muted-foreground outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
          aria-expanded={open}
          aria-label={t('جزئیات قیمت')}
          data-testid="price-more"
          onClick={() => {
            if (!open) track('price_check_open', { label: check.label })
            setOpen(!open)
          }}
        >
          <ChevronDown className={cn('size-4 transition-transform', open && 'rotate-180')} aria-hidden />
        </button>
      </div>
      {/* Smooth open and close: rows 0fr to 1fr and opacity in 200 ms; none under prefers-reduced-motion. */}
      <div
        className={cn('grid transition-[grid-template-rows,opacity] duration-200 ease-out motion-reduce:transition-none', open ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0')}
        aria-hidden={!open}
        data-state={open ? 'open' : 'closed'}
        data-testid="price-details-wrap"
      >
        <div className="min-h-0 overflow-hidden">
          <ul className="m-0 mb-1.5 flex list-none flex-col gap-1 border-t p-0 pt-2 text-[13px] leading-5" data-testid="price-details">
            <li>
              {t('قیمت منصفانه')}:{' '}
              <b className="tabular-nums">
                {fa(check.lo)} {t('تا')} {fa(check.hi)}
              </b>{' '}
              <bdi dir="ltr">{unit}</bdi>
            </li>
            <li>{check.pct >= 50 ? t('گران‌تر از {n}٪ آگهی‌های مشابه', { n: fa(check.pct) }) : t('ارزان‌تر از {n}٪ آگهی‌های مشابه', { n: fa(cheaper) })}</li>
            <li className="text-muted-foreground" data-testid="price-scope">
              {check.scope === 'area' && place ? t('مقایسه با آگهی‌های مشابه حوالی {area}', { area: place }) : t('مقایسه با آگهی‌های مشابه کل شهر')}
            </li>
            {check.label === 'very_low' ? <li className="font-bold text-no">{t('قبل از دیدن خانه، پولی واریز نکنید.')}</li> : null}
            <li className="text-xs text-muted-foreground">{t('فقط قیمت مقایسه شده، نه کیفیت خانه.')}</li>
          </ul>
        </div>
      </div>
    </section>
  )
}
