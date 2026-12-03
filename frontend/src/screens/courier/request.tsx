import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AtSign, Bell, CircleOff, ExternalLink, Info, MessageCircle, Route, Send, Share2, TimerOff, type LucideIcon } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { showToast } from '@/components/app-toast'
import { StateScreen } from '@/components/state-screen'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { track } from '@/lib/report'
import { getWebApp, isVersionAtLeast } from '@/lib/telegram'
import { AlertSheet } from './alert-sheet'
import { courierFetch, CourierError, errorCode, isAnonymous, unwrap, type RouteKeys } from './api'
import { requestLogin } from '@/lib/web'
import { query } from './filters'
import { isTrip, nounFor, placeKey, sideOfCard } from './format'
import { ProhibitedButton } from './guide'
import { Page } from './page'
import { useFeature } from './access'
import { CarrySection, DescriptionCard, ReportLink, ReportSheet, RequestHero, WhoCard } from './request-v4'
import { useLocations } from './route-sheet'
import { copyWithToast, failedScreen, openLink, requestLink, SlowNote, useAfter } from './states'
import type { components } from '@/api/courier-schema.gen'

type Detail = components['schemas']['RequestDetail']


export const requestKey = (id: string | number) => ['courier', 'request', String(id)]

export const routeUrl = (route: RouteKeys) => `/${query({ side: route.side, from: route.origin, to: route.destination })}`

// «مسافرهای همین مسیر» and the alert: every dead end offers both.
export function OtherWay({ icon, title, sub, route, testId, back }: { icon: LucideIcon; title: string; sub?: string; route?: RouteKeys; testId: string; back?: string | (() => void) }) {
  const navigate = useNavigate()
  const [alert, setAlert] = useState(false)
  const noun = route ? nounFor(route.side) : 'مسافر'
  useEffect(() => track('courier_dead_end_shown', { screen: testId }), [testId])
  return (
    <Page tab={null} back={back ?? '/'} testId={testId}>
      <StateScreen icon={icon} title={title} description={sub}>
        <div className="flex w-full flex-col gap-2">
          <Button
            className="w-full"
            onClick={() => {
              track('courier_dead_end_action', { screen: testId, action: 'same_route' })
              navigate(route ? routeUrl(route) : '/')
            }}
            data-testid="same-route"
          >
            <Route />
            {noun === 'مسافر' ? 'مسافرهای همین مسیر' : 'بسته‌های همین مسیر'}
          </Button>
          <Button
            variant="outline"
            className="w-full"
            onClick={() => {
              track('courier_dead_end_action', { screen: testId, action: 'alert' })
              setAlert(true)
            }}
            data-testid="other-alert"
          >
            <Bell />
            گوش به زنگ
          </Button>
        </div>
      </StateScreen>
      <AlertSheet open={alert} onClose={() => setAlert(false)} draft={{ side: route?.side ?? 'DEMAND', from: route?.origin ?? '', to: route?.destination ?? '', month: '', size: '' }} />
    </Page>
  )
}

function keysOf(card: Pick<Detail, 'type' | 'origin' | 'stops'>): RouteKeys {
  return { side: sideOfCard(card), origin: placeKey(card.origin), destination: card.stops[0] ? placeKey(card.stops[0]) : '' }
}

function Loading({ back }: { back: () => void }) {
  const slow = useAfter(5000, true)
  return (
    <Page tab={null} back={back} testId="request-loading">
      <div className="flex flex-col gap-3 p-4 md:grid md:grid-cols-2 md:gap-6 md:p-6">
        <Card className="!gap-2 !p-4">
          <Skeleton className="h-5 w-24" />
          <Skeleton className="h-8 w-[70%]" />
          <Skeleton className="h-4 w-[55%]" />
        </Card>
        <Card className="!gap-2 !p-4">
          <Skeleton className="h-4 w-[70%]" />
          <Skeleton className="h-4 w-[55%]" />
          <Skeleton className="h-4 w-[70%]" />
          <Skeleton className="h-4 w-[40%]" />
        </Card>
        {slow ? <SlowNote /> : null}
      </div>
    </Page>
  )
}

// C05.8. The clipboard is denied in some WebViews: Telegram's share sheet then, and C18.12 says why on an old client.
async function share(id: number) {
  const url = requestLink(id)
  const old = !isVersionAtLeast('6.1')
  const copied = await copyWithToast(url, old ? 'لینک کپی شد. برای اشتراک مستقیم تلگرام را به‌روز کنید.' : 'لینک کپی شد', 'لینک کپی نشد')
  if (!copied && !old) getWebApp()?.openTelegramLink?.(`https://t.me/share/url?url=${encodeURIComponent(url)}`)
}

function Actions({ main, id }: { main: ReactNode; id: number }) {
  return (
    <div className="flex items-center gap-2">
      <div className="min-w-0 flex-1">{main}</div>
      <Button
        variant="outline"
        size="icon"
        aria-label="اشتراک‌گذاری"
        onClick={() => {
          track('courier_request_share', { id })
          void share(id)
        }}
        data-testid="share"
      >
        <Share2 />
      </Button>
    </div>
  )
}

function Body({ item, extra, onReport }: { item: Detail; extra?: ReactNode; onReport?: () => void }) {
  return (
    <div className="flex flex-col gap-3">
      <CarrySection item={item} />
      <WhoCard item={item} />
      <DescriptionCard item={item} />
      {extra}
      <div className="flex items-center justify-between gap-2">
        <ProhibitedButton />
        {onReport ? <ReportLink onOpen={onReport} /> : null}
      </div>
    </div>
  )
}

export function ResultUnknown({ onMine }: { onMine: () => void }) {
  useEffect(() => track('courier_result_unknown_shown'), [])
  return (
    <Page tab={null} testId="result-unknown">
      <div className="flex h-full flex-col items-center justify-center gap-3 p-4">
        <span className="flex items-center gap-2 text-sm font-semibold">
          <Spinner />
          اتصال قطع شد. نتیجه را بررسی می‌کنیم…
        </span>
        <Button
          variant="outline"
          className="w-full md:max-w-[320px]"
          onClick={() => {
            track('courier_result_unknown_mine_tap')
            onMine()
          }}
        >
          دیدن درخواست‌های من
        </Button>
      </div>
    </Page>
  )
}

export function RequestScreen() {
  const { id = '' } = useParams()
  const requestId = Number(id) || null
  const navigate = useNavigate()
  const location = useLocation()
  const client = useQueryClient()
  const state = (location.state ?? {}) as { fromLink?: boolean; list?: string; from?: string }
  const detail = useQuery({
    queryKey: requestKey(id),
    queryFn: () => unwrap(courierFetch<Detail>(`requests/${id}/`)),
    refetchOnWindowFocus: true,
    staleTime: 0,
    retry: (count, error) => count < 1 && ['offline', 'network_error', 'server_error'].includes(errorCode(error)),
  })
  const [alert, setAlert] = useState(false)
  const [report, setReport] = useState(false)
  const reportOn = useFeature('v4_report')
  const locations = useLocations()
  const countryName = (code: string) => locations.data?.countries.find((row) => row.code === code)?.name_fa ?? ''
  const item = detail.data

  useEffect(() => {
    if (item) track('courier_request_open', { id: item.id, kind: item.type, from: state.fromLink ? 'link' : state.list !== undefined ? 'list' : (state.from ?? 'direct'), reach: item.reach, trust_count: item.trust_count })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item?.id])

  // C01.4: from a channel post, back is the list of that route. From the list, it is the list as it was left.
  const back = () => {
    if (item && state.fromLink) navigate(routeUrl(keysOf(item)), { replace: true })
    else if (state.list !== undefined) navigate(`/${state.list}`)
    else navigate('/')
  }

  // C05.10: only a change seen on return says so, not the first answer.
  const seen = useRef('')
  useEffect(() => {
    if (!item) return
    const now = JSON.stringify(item)
    if (seen.current && seen.current !== now) {
      showToast({ message: 'این درخواست تازه شد', icon: 'info' })
      track('courier.c05.detail_edited')
    }
    seen.current = now
  }, [item])

  const code = detail.isError ? errorCode(detail.error) : null
  useEffect(() => {
    if (code) track('courier_request_open_failed', { id: requestId, code })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [code])
  useEffect(() => {
    if (code === 'own_request') {
      const own = (detail.error as CourierError).failure.requestId
      track('courier.c05.detail_own')
      navigate(own ? `/me/requests/${own}` : '/me/requests', { replace: true })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [code])

  if (detail.isLoading || code === 'own_request') return <Loading back={back} />
  if (detail.isError && !item) {
    const route = detail.error instanceof CourierError ? detail.error.failure.route : undefined
    if (code === 'request_inactive') return <OtherWay icon={CircleOff} title="این درخواست دیگر فعال نیست" route={route} back={back} testId="request-inactive" />
    if (code === 'request_date_passed') return <OtherWay icon={TimerOff} title="تاریخ این پرواز گذشته است" route={route} back={back} testId="request-date-passed" />
    return (
      <Page tab={null} back={back}>
        {failedScreen(detail.error, () => void detail.refetch())}
      </Page>
    )
  }
  if (!item) return null

  const route = keysOf(item)
  const alertButton = (
    <Button className="w-full" onClick={() => setAlert(true)} data-testid="request-alert">
      <Bell />
      گوش به زنگ
    </Button>
  )
  // 2026-12-03: the contact shows at once. No request to the other side, no waiting for an accept.
  const contact = item.contact ?? null
  const source = item.source_url ?? null
  let main: ReactNode
  let notice: ReactNode = null
  if (isAnonymous()) {
    // Web mode: a visitor signs in first, then the same page shows the contact.
    main = (
      <Button
        className="w-full"
        onClick={async () => {
          track('courier_contact_login_tap', { id: item.id })
          if (await requestLogin('courier_contact')) void client.invalidateQueries({ queryKey: requestKey(id) })
        }}
        data-testid="contact-login"
      >
        <MessageCircle />
        پیام بده
      </Button>
    )
  } else if (contact) {
    main = (
      <Button
        className="ph-no-capture w-full"
        onClick={() => {
          track('courier_contact_open_tap', { id: item.id, target: contact.telegram_username ? 'username' : 'telegram_id' })
          openChat(contact.url, contact.telegram_username)
        }}
        data-testid="contact-send"
      >
        <MessageCircle />
        پیام بده
      </Button>
    )
    notice = <DirectContact item={item} contact={contact} source={source} />
  } else if (source) {
    main = (
      <Button
        className="ph-no-capture w-full"
        onClick={() => {
          track('courier_contact_open_tap', { id: item.id, target: 'source' })
          openLink(source)
        }}
        data-testid="source-open"
      >
        <ExternalLink />
        دیدن پست اصلی
      </Button>
    )
    notice = <Note icon={Info} testId="imported-note" text="راه تماس در پست اصلی است." />
  } else {
    main = alertButton
    notice = <Note icon={Info} testId="no-contact" text="راه تماسی از ایشان نداریم." />
  }

  const foot = <Actions main={main} id={item.id} />
  return (
    <Page tab={null} back={back} foot={<div className="md:hidden">{foot}</div>} testId="request">
      <div className="md:grid md:grid-cols-2 md:items-start md:gap-6 md:px-6 md:py-5">
        <div className="md:overflow-hidden md:rounded-2xl">
          <RequestHero item={item} countryName={countryName} />
        </div>
        <div className="flex flex-col gap-3 p-3 md:p-0">
          <Body item={item} extra={notice} onReport={reportOn ? () => setReport(true) : undefined} />
          <div className="mt-3 hidden md:block">{foot}</div>
        </div>
      </div>
      {reportOn ? <ReportSheet id={item.id} open={report} onClose={() => setReport(false)} /> : null}
      <AlertSheet open={alert} onClose={() => setAlert(false)} draft={{ side: route.side, from: route.origin, to: route.destination, month: '', size: '' }} />
    </Page>
  )
}

type Contact = NonNullable<Detail['contact']>

// t.me links open inside Telegram; a tg://user link (no username) goes to the client itself.
function openChat(url: string, username?: string | null) {
  if (url.startsWith('https://')) {
    if (openLink(url)) return
  } else if (url.startsWith('tg://')) {
    try {
      window.location.href = url
      return
    } catch {
      // Falls through to the copy below.
    }
  }
  if (username) void copyWithToast(`@${username}`, 'تلگرام باز نشد. نام کاربری کپی شد.', 'تلگرام باز نشد')
}

function DirectContact({ item, contact, source }: { item: Detail; contact: Contact; source: string | null }) {
  useEffect(() => {
    track('courier_contact_shown', { request_id: item.id, has_username: Boolean(contact.telegram_username), has_telegram_id: Boolean(contact.telegram_user_id), has_source: Boolean(source), surface: 'direct' })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item.id])
  return (
    <Card className="!gap-2 !p-4" data-testid="direct-contact">
      <b className="text-[13px] font-bold">{isTrip(item) ? 'راه تماس با مسافر' : 'راه تماس با صاحب بسته'}</b>
      {contact.first_name ? <span className="ph-no-capture text-[14px]">{contact.first_name}</span> : null}
      {contact.telegram_username ? (
        <span className="flex items-center gap-2">
          <AtSign className="size-4" aria-hidden />
          <bdi dir="ltr" className="ph-no-capture text-[15px] font-bold" data-testid="contact-username">
            @{contact.telegram_username}
          </bdi>
        </span>
      ) : contact.telegram_user_id ? (
        <span className="flex items-center gap-2">
          <Send className="size-4" aria-hidden />
          <bdi dir="ltr" className="ph-no-capture text-[15px] font-bold" data-testid="contact-id">
            {contact.telegram_user_id}
          </bdi>
        </span>
      ) : null}
      {source ? (
        <Button
          variant="outline"
          className="w-full"
          onClick={() => {
            track('courier_contact_open_tap', { id: item.id, target: 'source' })
            openLink(source)
          }}
          data-testid="source-open"
        >
          <ExternalLink />
          دیدن پست اصلی
        </Button>
      ) : null}
    </Card>
  )
}

function Note({ icon: Icon, text, testId }: { icon: LucideIcon; text: string; testId: string }) {
  return (
    <Alert data-testid={testId}>
      <Icon />
      <AlertDescription>{text}</AlertDescription>
    </Alert>
  )
}
