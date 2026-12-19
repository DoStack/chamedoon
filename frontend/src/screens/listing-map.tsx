import 'maplibre-gl/dist/maplibre-gl.css'
import type { Map as MapLibreMap } from 'maplibre-gl'
import { MapPin, Minus, Navigation, Plus } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { Navigate, useLocation, useNavigate, useParams } from 'react-router-dom'
import type { Listing } from '@/api/types'
import { Price } from '@/components/listing-card'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { getMeta } from '@/lib/access'
import { useBack } from '@/lib/back'
import { placeLine, roomsLabel } from '@/lib/format'
import { openExternal } from '@/lib/links'
import { track } from '@/lib/report'
import { useListing } from '@/lib/use-listing'

const ZOOM = 16
const LOAD_MS = 15_000
// GeoNames CC BY 4.0: credited wherever a postcode point is shown.
const GEONAMES = '<a href="https://www.geonames.org/" target="_blank" rel="noopener">GeoNames</a>'

type Pin = NonNullable<Listing['pin']>

function hasWebGl() {
  const canvas = document.createElement('canvas')
  return Boolean(canvas.getContext('webgl2') ?? canvas.getContext('webgl'))
}

export function directionsUrl(pin: Pin) {
  return `https://www.google.com/maps/dir/?api=1&destination=${pin.lat.toFixed(6)},${pin.lng.toFixed(6)}`
}

// The one exact spot of a listing (home/geo.py). Reached only from a listing that has a pin; without one it is the detail.
export function ListingMapScreen() {
  const params = useParams()
  const navigate = useNavigate()
  const location = useLocation()
  const id = Number(params.id)
  const data = useListing(id)
  const listing = data.listing
  const inApp = location.key !== 'default' && !(location.state as { fromLink?: boolean } | null)?.fromLink
  const toDetail = () => void (inApp ? navigate(-1) : navigate(`/listing/${id}`, { replace: true }))
  useBack(toDetail)
  useEffect(() => {
    if (listing?.pin) track('listing_map_view', { listing_id: id, precision: listing.pin.precision, from: inApp ? 'detail' : 'link' })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [listing?.id])

  const styleUrl = getMeta()?.map_style_url
  if (!Number.isInteger(id)) return <Navigate to="/" replace />
  if (data.loading) return <Skeleton className="h-full w-full rounded-none" />
  if (!listing || !listing.pin || listing.state === 'closed' || !styleUrl) return <Navigate to={`/listing/${id}`} replace state={location.state} />

  const pin = listing.pin
  return (
    <div className="flex h-full flex-col" data-testid="listing-map">
      <PinMap key={listing.id} styleUrl={styleUrl} pin={pin} onFail={() => navigate(`/listing/${id}`, { replace: true })} />
      <div className="app-footer">
        <div className="mx-auto flex w-full max-w-lg flex-col gap-2.5">
          <div className="flex items-baseline justify-between gap-3">
            <span className="min-w-0 truncate text-[15px] font-extrabold">{roomsLabel(listing)}</span>
            <Price card={listing} />
          </div>
          <div className="flex items-center gap-1 text-sm text-muted-foreground" data-testid="listing-map-place">
            <MapPin className="size-3.5 flex-none" aria-hidden />
            <span className="truncate">{placeLine(listing)}</span>
          </div>
          <Button
            variant="outline"
            className="w-full"
            onClick={() => {
              track('listing_map_directions', { listing_id: id })
              openExternal(directionsUrl(pin))
            }}
          >
            <Navigation />
            مسیریابی
          </Button>
        </div>
      </div>
    </div>
  )
}

function PinMap({ styleUrl, pin, onFail }: { styleUrl: string; pin: Pin; onFail: () => void }) {
  const element = useRef<HTMLDivElement>(null)
  const map = useRef<MapLibreMap | null>(null)
  const failed = useRef(onFail)
  failed.current = onFail

  useEffect(() => {
    let over = false
    let instance: MapLibreMap | null = null
    const fail = () => {
      if (over) return
      over = true
      track('listing_map_failed')
      failed.current()
    }
    const timer = window.setTimeout(fail, LOAD_MS)
    if (!hasWebGl()) {
      fail()
      return () => window.clearTimeout(timer)
    }
    void import('maplibre-gl')
      .then((module) => {
        if (over || !element.current) return
        const maplibre = (module as unknown as { default?: typeof module }).default ?? module
        instance = new maplibre.Map({
          container: element.current,
          style: styleUrl,
          center: [pin.lng, pin.lat],
          zoom: ZOOM,
          minZoom: 3,
          dragRotate: false,
          pitchWithRotate: false,
          touchPitch: false,
          attributionControl: { compact: true, customAttribution: pin.precision === 'postcode' ? GEONAMES : undefined },
        })
        instance.touchZoomRotate.disableRotation()
        map.current = instance
        const dot = document.createElement('div')
        dot.setAttribute('data-testid', 'listing-pin')
        dot.setAttribute('aria-label', 'محل خانه')
        // The drop shape is rotated inside: MapLibre moves the marker with `transform`, which a `rotate` on it would turn too.
        dot.className = 'pb-1'
        dot.innerHTML =
          '<div class="grid size-10 -rotate-45 place-items-center rounded-full rounded-bl-none border-[3px] border-white bg-primary shadow-md"><svg class="rotate-45" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 10.5 12 3l9 7.5V21H3z"/></svg></div>'
        new maplibre.Marker({ element: dot, anchor: 'bottom' }).setLngLat([pin.lng, pin.lat]).addTo(instance)
        instance.on('error', (event) => {
          if (!instance?.isStyleLoaded() && !('tile' in event)) fail()
        })
        instance.once('load', () => {
          window.clearTimeout(timer)
          instance?.resize()
          instance?.jumpTo({ center: [pin.lng, pin.lat] })
        })
      })
      .catch(fail)
    // The footer and the safe areas settle after the first paint: keep the pin in the middle of what is left.
    const watch = new ResizeObserver(() => {
      instance?.resize()
      instance?.jumpTo({ center: [pin.lng, pin.lat] })
    })
    if (element.current) watch.observe(element.current)
    return () => {
      over = true
      watch.disconnect()
      window.clearTimeout(timer)
      instance?.remove()
      map.current = null
    }
  }, [styleUrl, pin.lat, pin.lng, pin.precision])

  return (
    <div className="relative min-h-0 flex-1">
      {/* maplibre-gl.css makes its container position: relative, so the size comes from h-full, not inset. */}
      <div ref={element} className="h-full w-full" />
      <div className="absolute top-3 left-3 flex flex-col gap-2">
        <Button variant="outline" size="icon" className="size-11 bg-background" aria-label="بزرگ‌نمایی" onClick={() => map.current?.zoomIn({ duration: 150 })}>
          <Plus />
        </Button>
        <Button variant="outline" size="icon" className="size-11 bg-background" aria-label="کوچک‌نمایی" onClick={() => map.current?.zoomOut({ duration: 150 })}>
          <Minus />
        </Button>
      </div>
    </div>
  )
}
