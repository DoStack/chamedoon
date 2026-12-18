// Public listing pages: data layer. Source: src/data/listings.json (scripts/fetch-listings.mjs).
// The backend export carries no phone, handle, email, owner name, raw ad text or photo; this file scrubs once more
// so a template can never print contact data even if the export grows by mistake.
import raw from '../data/listings.json';
import { CITIES, cityBySlug, type CityMeta, type Lang } from './site';
import { money, num, typeLabel } from './format';

export interface Housing {
  id: number; slug: string; state: 'active' | 'closed'; kind: string; country: string; metro: string; city_fa: string;
  area_fa: string; area_en: string; property_type: string; rental_mode: string; term: string | null;
  price_amount: number | null; price_max: number | null; price_currency: string | null; price_period: string | null; price_monthly: number | null;
  rooms: number | null; size_m2: number | null; furnished: string | null; bills_included: string | null; registration: string | null;
  lister_type: string | null; available_from: string | null; available_to: string | null; min_term_months: number | null;
  price_check: string | null; summary_fa: string; summary_en: string; first_seen: string; last_seen: string; updated_at: string;
}
export interface Place { country: string; city: string; name_fa: string; name_en: string }
export interface Courier {
  id: number; type: 'SUPPLY' | 'DEMAND'; state: 'active' | 'closed'; origin: Place; stops: Place[]; date: string | null; date_kind: string | null;
  capacity_kg: number | null; weight_kg: number | null; categories: { code: string; name_fa: string; name_en: string }[]; created_at: string; updated_at: string;
}
interface Raw { generated_at: string; source?: string; housing: Housing[]; courier: Courier[] }

const data = raw as unknown as Raw;
export const listingsAt = data.generated_at;
export const listingsDay = listingsAt.slice(0, 10);
const NOW = new Date(listingsAt).getTime();
const DAY = 86400000;
/** A closed listing keeps its page and answers 200. After this many days since it closed the page gets noindex. */
export const GRACE_DAYS = 60;
export const PAGE_SIZE = 24;
export const MIN_PLP = 3; // a type or area list is built only with this many live listings (no thin pages)
export const MIN_AREA = 5;

// --- privacy: a second, independent scrub (the first one is on the server) --------------------------------------
const BAD = /(@|https?:|www\.|t\.me|telegram|whatsapp|wa\.me|instagram|\+?\d[\d\s().-]{6,}\d|[\w.+-]+\.(?:com|ca|de|ir|org|net)\b)/i;
export const safeText = (s: unknown): string => {
  const t = String(s ?? '').replace(/\s+/g, ' ').trim();
  return t && !BAD.test(t) ? t : '';
};

// --- housing ----------------------------------------------------------------------------------------------------
const ok = (h: Housing) => h.kind === 'offer' && !!CITIES.find((c) => c.slug === h.metro) && !!h.slug;
export const housing: Housing[] = data.housing.filter(ok).map((h) => ({ ...h, area_fa: safeText(h.area_fa), area_en: safeText(h.area_en), summary_fa: safeText(h.summary_fa), summary_en: safeText(h.summary_en) }));
const byId = new Map(housing.map((h) => [h.id, h]));
export const housingById = (id: number) => byId.get(id);

const ageDays = (iso: string) => Math.floor((NOW - new Date(iso).getTime()) / DAY);
export const isLive = (h: Housing) => h.state === 'active';
/** Indexable: live, or closed less than GRACE_DAYS ago. */
export const indexable = (h: Housing) => isLive(h) || ageDays(h.updated_at) <= GRACE_DAYS;
export const lastmod = (iso: string) => iso.slice(0, 10);

export const pdpPath = (h: Housing, lang: Lang = 'fa') => `/${lang}/${h.metro}/listing/${h.slug}/`;

export const cityListings = (city: string) => housing.filter((h) => h.metro === city);
export const liveListings = (city: string) => cityListings(city).filter(isLive).sort((a, b) => b.updated_at.localeCompare(a.updated_at));

// --- list filters -----------------------------------------------------------------------------------------------
export type Kind = 'all' | 'room' | 'basement' | 'studio' | 'apartment' | 'house' | 'whole-unit' | 'sublet';
export const KINDS: Kind[] = ['room', 'basement', 'studio', 'apartment', 'house', 'whole-unit', 'sublet'];
export const kindLabel = (k: Kind, lang: Lang) => {
  if (k === 'all') return lang === 'fa' ? 'خانه' : 'Rentals';
  if (k === 'whole-unit') return lang === 'fa' ? 'واحد کامل' : 'Whole unit';
  if (k === 'sublet') return lang === 'fa' ? 'ساب‌لیز' : 'Sublet';
  return typeLabel(k, lang);
};
export const kindMatches = (h: Housing, k: Kind) => {
  if (k === 'all') return true;
  if (k === 'sublet') return h.rental_mode === 'sublet';
  if (k === 'whole-unit') return ['apartment', 'house', 'studio'].includes(h.property_type);
  return h.property_type === k;
};
export const areaSlug = (name: string) => name.normalize('NFKD').replace(/[^\x00-\x7f]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32).replace(/-+$/, '');

export interface Area { slug: string; fa: string; en: string; n: number }
export const areasOf = (city: string): Area[] => {
  const m = new Map<string, Area>();
  for (const h of liveListings(city)) {
    const slug = areaSlug(h.area_en);
    if (!slug) continue;
    const a = m.get(slug) || { slug, fa: h.area_fa || h.area_en, en: h.area_en, n: 0 };
    a.n++;
    m.set(slug, a);
  }
  return [...m.values()].filter((a) => a.n >= MIN_AREA).sort((a, b) => b.n - a.n);
};
export const kindsOf = (city: string): Kind[] => KINDS.filter((k) => liveListings(city).filter((h) => kindMatches(h, k)).length >= MIN_PLP);

export interface Plp { city: string; kind: Kind; area?: Area; page: number; pages: number; items: Housing[]; total: number }
export const plpPath = (city: string, lang: Lang, kind: Kind, page = 1, area?: string) => {
  const base = `/${lang}/${city}/listings/`;
  const seg = area ? `area/${area}/` : kind === 'all' ? '' : `${kind}/`;
  return page > 1 ? `${base}${seg}page/${page}/` : `${base}${seg}`;
};
/** Every list page of one city: all, per kind, per area, each paginated. */
export const plpsOf = (city: string): Plp[] => {
  const live = liveListings(city);
  const out: Plp[] = [];
  const add = (kind: Kind, items: Housing[], area?: Area) => {
    const pages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
    for (let p = 1; p <= pages; p++) out.push({ city, kind, area, page: p, pages, items: items.slice((p - 1) * PAGE_SIZE, p * PAGE_SIZE), total: items.length });
  };
  add('all', live);
  for (const k of kindsOf(city)) add(k, live.filter((h) => kindMatches(h, k)));
  for (const a of areasOf(city)) add('all', live.filter((h) => areaSlug(h.area_en) === a.slug), a);
  return out;
};
export const plpRest = (p: Plp) => plpPath(p.city, 'fa', p.kind, p.page, p.area?.slug).replace(`/fa/${p.city}/listings/`, '').replace(/\/$/, '');

// --- facts and generated summary (structured fields only, no filler) -------------------------------------------
export const priceText = (h: Housing, lang: Lang) => {
  if (h.price_amount == null || !h.price_currency) return null;
  const per = h.price_period === 'week' ? (lang === 'fa' ? 'در هفته' : 'per week') : h.price_period === 'day' ? (lang === 'fa' ? 'در روز' : 'per day') : lang === 'fa' ? 'در ماه' : 'per month';
  const p = h.price_max && h.price_max > h.price_amount ? `${money(h.price_amount, h.price_currency, lang)}–${money(h.price_max, h.price_currency, lang)}` : money(h.price_amount, h.price_currency, lang);
  return `${p} ${per}`;
};
const furn = (h: Housing, lang: Lang) => (h.furnished === 'yes' ? (lang === 'fa' ? 'مبله' : 'furnished') : h.furnished === 'no' ? (lang === 'fa' ? 'بدون مبل' : 'unfurnished') : null);
const bills = (h: Housing, lang: Lang) => (h.bills_included === 'yes' ? (lang === 'fa' ? 'هزینهٔ قبوض (آب، برق، گاز، اینترنت) در اجاره است' : 'bills are included') : h.bills_included === 'no' ? (lang === 'fa' ? 'قبوض جدا حساب می‌شود' : 'bills are extra') : null);
const verdict = (h: Housing, lang: Lang) => {
  const v = h.price_check;
  if (!v) return null;
  if (/below|low|cheap/i.test(v)) return lang === 'fa' ? 'قیمت از میانهٔ بازار برای همین نوع خانه و محله پایین‌تر است' : 'the asking rent is below the market median for this type and area';
  if (/above|high|expens/i.test(v)) return lang === 'fa' ? 'قیمت از میانهٔ بازار برای همین نوع خانه و محله بالاتر است' : 'the asking rent is above the market median for this type and area';
  if (/fair|market|normal|typical/i.test(v)) return lang === 'fa' ? 'قیمت نزدیک میانهٔ بازار برای همین نوع خانه و محله است' : 'the asking rent is close to the market median for this type and area';
  return null;
};
export const areaName = (h: Housing, lang: Lang) => (lang === 'fa' ? h.area_fa || h.area_en : h.area_en || h.area_fa);
export const cityName = (h: Housing, lang: Lang) => { const c = cityBySlug(h.metro); return lang === 'fa' ? c.fa : c.en; };
export const modeLabel = (h: Housing, lang: Lang) =>
  h.rental_mode === 'sublet' ? (lang === 'fa' ? 'ساب‌لیز' : 'sublet') : h.rental_mode === 'lease_transfer' ? (lang === 'fa' ? 'انتقال قرارداد' : 'lease transfer') : h.rental_mode === 'short_term' ? (lang === 'fa' ? 'کوتاه‌مدت' : 'short term') : h.rental_mode === 'long_term' ? (lang === 'fa' ? 'بلندمدت' : 'long term') : null;
export const heading = (h: Housing, lang: Lang) => {
  const a = areaName(h, lang);
  const t = typeLabel(h.property_type, lang);
  return lang === 'fa' ? `اجارهٔ ${t}${a ? ` در ${a}` : ''}، ${cityName(h, lang)}` : `${t} for rent${a ? ` in ${a}` : ''}, ${cityName(h, lang)}`;
};
/** Facts table rows: label, value. Only fields that exist. */
export const facts = (h: Housing, lang: Lang): [string, string][] => {
  const fa = lang === 'fa';
  const rows: [string, string | null][] = [
    [fa ? 'نوع' : 'Type', typeLabel(h.property_type, lang)],
    [fa ? 'اجارهٔ درخواستی' : 'Asking rent', priceText(h, lang)],
    [fa ? 'شهر' : 'City', cityName(h, lang)],
    [fa ? 'محله' : 'Area', areaName(h, lang) || null],
    [fa ? 'تعداد اتاق' : 'Bedrooms', h.rooms != null ? num(h.rooms, lang) : null],
    [fa ? 'متراژ' : 'Size', h.size_m2 ? `${num(h.size_m2, lang)} ${fa ? 'متر مربع' : 'm²'}` : null],
    [fa ? 'مبله' : 'Furnished', furn(h, lang)],
    [fa ? 'نوع قرارداد' : 'Lease type', modeLabel(h, lang)],
    [fa ? 'حداقل مدت' : 'Minimum term', h.min_term_months ? `${num(h.min_term_months, lang)} ${fa ? 'ماه' : 'months'}` : null],
    [fa ? 'قبوض' : 'Bills', bills(h, lang)],
    [fa ? 'آگهی‌دهنده' : 'Listed by', h.lister_type === 'owner' ? (fa ? 'مالک' : 'owner') : h.lister_type === 'agent' ? (fa ? 'مشاور' : 'agent') : h.lister_type === 'tenant' ? (fa ? 'مستأجر' : 'tenant') : null],
  ];
  return rows.filter((r): r is [string, string] => !!r[1]);
};
/** One factual paragraph from structured fields. Same text for every reader; no adjectives the data does not carry. */
export const summary = (h: Housing, lang: Lang): string => {
  const fa = lang === 'fa';
  const a = areaName(h, lang);
  const price = priceText(h, lang);
  const bits: string[] = [];
  if (fa) {
    bits.push(`این آگهی اجارهٔ ${typeLabel(h.property_type, 'fa')}${a ? ` در محلهٔ ${a}` : ''} در ${cityName(h, 'fa')} است${price ? ` و اجارهٔ درخواستی ${price} ثبت شده` : ''}.`);
    const f: string[] = [];
    if (h.rooms != null) f.push(`${num(h.rooms, 'fa')} اتاق‌خواب`);
    if (h.size_m2) f.push(`${num(h.size_m2, 'fa')} متر مربع`);
    const fu = furn(h, 'fa'); if (fu) f.push(fu);
    if (f.length) bits.push(`مشخصات: ${f.join('، ')}.`);
    if (h.available_from) bits.push(`تاریخ شروع: ${h.available_from}${h.available_to ? ` تا ${h.available_to}` : ''}.`);
    const b = bills(h, 'fa'); if (b) bits.push(`${b}.`);
    const v = verdict(h, 'fa'); if (v) bits.push(`بررسی قیمت چمدون: ${v}.`);
  } else {
    bits.push(`This is a ${typeLabel(h.property_type, 'en').toLowerCase()} for rent${a ? ` in ${a}` : ''}, ${cityName(h, 'en')}${price ? `, asking ${price}` : ''}.`);
    const f: string[] = [];
    if (h.rooms != null) f.push(`${h.rooms} bedroom${h.rooms === 1 ? '' : 's'}`);
    if (h.size_m2) f.push(`${h.size_m2} m²`);
    const fu = furn(h, 'en'); if (fu) f.push(fu);
    if (f.length) bits.push(`Details: ${f.join(', ')}.`);
    if (h.available_from) bits.push(`Available from ${h.available_from}${h.available_to ? ` to ${h.available_to}` : ''}.`);
    const b = bills(h, 'en'); if (b) bits.push(`${b[0].toUpperCase()}${b.slice(1)}.`);
    const v = verdict(h, 'en'); if (v) bits.push(`Chamedoon price check: ${v}.`);
  }
  return bits.join(' ');
};
/** The text the lister wrote, already cleaned on the server; shown only when it is long enough to add something. */
export const ownText = (h: Housing, lang: Lang) => {
  const t = safeText(lang === 'fa' ? h.summary_fa : h.summary_en);
  return t.length >= 40 ? t : '';
};
export const similar = (h: Housing, n = 6): Housing[] =>
  liveListings(h.metro)
    .filter((x) => x.id !== h.id && x.property_type === h.property_type)
    .sort((a, b) => Math.abs((a.price_monthly ?? 1e9) - (h.price_monthly ?? 0)) - Math.abs((b.price_monthly ?? 1e9) - (h.price_monthly ?? 0)))
    .slice(0, n);
export const fallbackSimilar = (h: Housing, n = 6): Housing[] => {
  const s = similar(h, n);
  return s.length >= 3 ? s : [...s, ...liveListings(h.metro).filter((x) => x.id !== h.id && !s.includes(x))].slice(0, n);
};

// --- courier ----------------------------------------------------------------------------------------------------
const COUNTRY: Record<string, { slug: string; fa: string; en: string }> = {
  CA: { slug: 'canada', fa: 'کانادا', en: 'Canada' },
  DE: { slug: 'germany', fa: 'آلمان', en: 'Germany' },
  IR: { slug: 'iran', fa: 'ایران', en: 'Iran' },
};
const countryOf = (code: string) => COUNTRY[code.toUpperCase()];
export const courier: Courier[] = data.courier
  .filter((c) => c.origin && c.stops?.length && countryOf(c.origin.country) && countryOf(c.stops.at(-1)!.country) && c.origin.country !== c.stops.at(-1)!.country)
  .map((c) => ({ ...c, origin: cleanPlace(c.origin), stops: c.stops.map(cleanPlace) }));
function cleanPlace(p: Place): Place { return { country: p.country, city: safeText(p.city), name_fa: safeText(p.name_fa), name_en: safeText(p.name_en) }; }
export const courierDest = (c: Courier) => c.stops.at(-1)!;
export const routeKey = (c: Courier) => `${countryOf(c.origin.country).slug}-${countryOf(courierDest(c).country).slug}`;
export const routeLabel = (key: string, lang: Lang) => {
  const [a, b] = key.split('-').map((s) => Object.values(COUNTRY).find((c) => c.slug === s)!);
  return lang === 'fa' ? { from: a.fa, to: b.fa, title: `ارسال بار از ${a.fa} به ${b.fa}` } : { from: a.en, to: b.en, title: `Sending luggage and parcels from ${a.en} to ${b.en}` };
};
export const courierKind = (c: Courier) => (c.type === 'SUPPLY' ? 'trip' : 'request');
const placeSlug = (p: Place) => areaSlug(p.name_en || p.city);
export const courierSlug = (c: Courier) => `${routeKey(c)}-${placeSlug(c.origin) || 'city'}-${placeSlug(courierDest(c)) || 'city'}-${c.id}`.replace(/-+/g, '-');
export const courierPath = (c: Courier, lang: Lang = 'fa') => `/${lang}/${lang === 'fa' ? 'barbari' : 'courier'}/${courierKind(c)}/${courierSlug(c)}/`;
export const courierPlpPath = (key: string, lang: Lang = 'fa') => `/${lang}/${lang === 'fa' ? 'barbari' : 'courier'}/${key}/`;
export const courierIndexable = (c: Courier) => c.state === 'active' || ageDays(c.updated_at) <= GRACE_DAYS;
export const liveCourier = () => courier.filter((c) => c.state === 'active').sort((a, b) => b.updated_at.localeCompare(a.updated_at));
/** One list per route. Every route ever exported keeps its page (200); items shown are the live ones. */
export const courierRoutes = () => {
  const m = new Map<string, Courier[]>();
  for (const c of courier) m.set(routeKey(c), m.get(routeKey(c)) || []);
  for (const c of liveCourier()) m.get(routeKey(c))!.push(c);
  return [...m.entries()].map(([key, items]) => ({ key, items }));
};
export const placeName = (p: Place, lang: Lang) => (lang === 'fa' ? p.name_fa || p.name_en : p.name_en || p.name_fa) || p.city;
export const courierHeading = (c: Courier, lang: Lang) => {
  const o = placeName(c.origin, lang), d = placeName(courierDest(c), lang);
  return lang === 'fa'
    ? c.type === 'SUPPLY' ? `مسافر از ${o} به ${d}: ظرفیت حمل بار` : `درخواست حمل بار از ${o} به ${d}`
    : c.type === 'SUPPLY' ? `Traveler from ${o} to ${d}: luggage space` : `Parcel to carry from ${o} to ${d}`;
};
export const courierSummary = (c: Courier, lang: Lang) => {
  const o = placeName(c.origin, lang), d = placeName(courierDest(c), lang);
  const via = c.stops.length > 1 ? c.stops.slice(0, -1).map((p) => placeName(p, lang)).join(lang === 'fa' ? '، ' : ', ') : '';
  const kg = c.type === 'SUPPLY' ? c.capacity_kg : c.weight_kg;
  const cats = c.categories.map((x) => (lang === 'fa' ? x.name_fa : x.name_en)).filter(Boolean).join(lang === 'fa' ? '، ' : ', ');
  const dt = c.date ? c.date : null;
  if (lang === 'fa') {
    const p = [c.type === 'SUPPLY' ? `یک مسافر از ${o} به ${d} سفر می‌کند${via ? ` (با توقف در ${via})` : ''} و جا برای بار دارد.` : `کسی می‌خواهد بار یا بسته‌ای را از ${o} به ${d} برساند${via ? ` (از مسیر ${via})` : ''}.`];
    if (kg) p.push(`${c.type === 'SUPPLY' ? 'ظرفیت' : 'وزن'}: ${num(Number(kg), 'fa')} کیلوگرم.`);
    if (dt) p.push(`تاریخ ${c.date_kind === 'flexible' ? 'تقریبی' : ''}: ${dt}.`.replace('  ', ' '));
    if (cats) p.push(`دسته‌بندی: ${cats}.`);
    return p.join(' ');
  }
  const p = [c.type === 'SUPPLY' ? `A traveler goes from ${o} to ${d}${via ? ` via ${via}` : ''} and has room for luggage.` : `Someone needs a parcel carried from ${o} to ${d}${via ? ` via ${via}` : ''}.`];
  if (kg) p.push(`${c.type === 'SUPPLY' ? 'Capacity' : 'Weight'}: ${Number(kg)} kg.`);
  if (dt) p.push(`Date: ${dt}.`);
  if (cats) p.push(`Categories: ${cats}.`);
  return p.join(' ');
};

export const cities = CITIES;
export type { CityMeta };

/** Meta description: cut at a word boundary, never mid-word. */
export const cut = (s: string, n = 155) => {
  if (s.length <= n) return s;
  const t = s.slice(0, n);
  return t.slice(0, Math.max(t.lastIndexOf(' '), n - 30)).replace(/[\s,،؛:;.]+$/, '') + '…';
};
