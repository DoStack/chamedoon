import { TriangleAlert } from 'lucide-react'
import type { Card as CardData } from '@/api/types'
import { t } from '@/lib/locale'
import { cn } from '@/lib/utils'

// «سنجش قیمت» tag (backend home/pricing.py). The detail box is price-check.tsx, loaded only on the detail screen.

export type PriceCheckData = NonNullable<CardData['price_check']>
type Label = PriceCheckData['label']

const TAG: Record<Label, { text: string; className: string }> = {
  very_low: { text: 'خیلی پایین', className: 'bg-no-soft text-no' },
  low: { text: 'قیمت پایین', className: 'bg-ok-soft text-ok' },
  fair: { text: 'منصفانه', className: 'bg-secondary text-foreground' },
  high: { text: 'قیمت بالا', className: 'bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-300' },
}

export function PriceTag({ check, className }: { check: PriceCheckData; className?: string }) {
  const tag = TAG[check.label]
  return (
    <span className={cn('inline-flex h-6 items-center gap-1 rounded-full px-2.5 text-xs leading-none font-bold whitespace-nowrap', tag.className, className)} data-testid="price-tag" data-label={check.label}>
      {check.label === 'very_low' ? <TriangleAlert className="size-3.5" aria-hidden /> : null}
      {t(tag.text)}
    </span>
  )
}

// On a list card only what helps a choice: a cheap price, or a caution. «منصفانه» only when the person filtered by it;
// «قیمت بالا» never on a list.
export function CardPriceTag({ card, showFair = false }: { card: CardData; showFair?: boolean }) {
  const check = card.price_check
  if (!check || !(check.label === 'low' || check.label === 'very_low' || (showFair && check.label === 'fair'))) return null
  return <PriceTag check={check} />
}
