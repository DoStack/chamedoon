// Synthetic listing export for CI and privacy tests. No real data. Usage:
//   node scripts/make-listings-fixture.mjs            -> src/data/listings.fixture.json (small, committed)
//   node scripts/make-listings-fixture.mjs --n 320 --out src/data/listings.json   (large, adversarial, local test only)
import { writeFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const arg = (k, d) => { const i = process.argv.indexOf(`--${k}`); return i > 0 ? process.argv[i + 1] : d; };
const N = +arg('n', 40);
const out = resolve(root, arg('out', 'src/data/listings.fixture.json'));
const NOW = '2026-12-18T09:00:00Z';
let s = 7; const rnd = () => (s = (s * 16807) % 2147483647) / 2147483647;
const pick = (a) => a[Math.floor(rnd() * a.length)];
const cities = [['toronto', 'تورنتو', 'CAD'], ['montreal', 'مونترال', 'CAD'], ['vancouver', 'ونکوور', 'CAD'], ['berlin', 'برلین', 'EUR']];
const areas = [['نورث یورک', 'North York'], ['اسکاربرو', 'Scarborough'], ['میسیساگا', 'Mississauga'], ['داون‌تاون', 'Downtown'], ['ریچموند هیل', 'Richmond Hill']];
const types = ['room', 'basement', 'apartment', 'studio', 'house'];
// Adversarial summaries: every one carries contact data that must never reach a page.
const bad = [
  'اتاق تمیز، تماس 416-555-0142 مهدی', 'پیام به @mehdi_rent در تلگرام', 'whatsapp +1 647 555 0199', 'https://t.me/someone اتاق',
  'ایمیل: owner@example.com', 'www.kijiji.ca/v-room/12345 ', 'تلفن ۰۹۱۲۳۴۵۶۷۸۹ زنگ بزنید', 'instagram: roomsto', 'contact via telegram',
];
const housing = []; const courier = [];
for (let i = 0; i < N; i++) {
  const [metro, city_fa, cur] = pick(cities); const [af, ae] = pick(areas); const t = pick(types);
  const days = i % 9 === 0 ? 20 + Math.floor(rnd() * 120) : Math.floor(rnd() * 20);
  const upd = new Date(Date.parse(NOW) - days * 86400000).toISOString();
  const text = i % 3 === 0 ? pick(bad) : i % 3 === 1 ? '' : 'اتاق روشن نزدیک مترو، شامل قبوض';
  housing.push({
    id: 1000 + i, state: days > 30 ? 'closed' : 'active', kind: 'offer', country: cur === 'EUR' ? 'DE' : 'CA', metro, city_fa,
    area_fa: i % 7 === 0 ? 'محله @x_y' : af, area_en: i % 11 === 0 ? 'Area 416-555-0100' : ae, property_type: t, rental_mode: i % 8 === 0 ? 'sublet' : 'lease', term: null,
    price_amount: 700 + Math.floor(rnd() * 1800), price_max: null, price_currency: cur, price_period: 'month', price_monthly: null,
    rooms: 1 + (i % 3), size_m2: i % 2 ? 18 + (i % 40) : null, furnished: i % 2 ? 'yes' : 'no', bills_included: i % 3 ? 'yes' : null, registration: null,
    lister_type: null, available_from: '2027-01-01', available_to: null, min_term_months: null, price_check: i % 4 ? null : 'fair',
    summary_fa: text, summary_en: text ? text : '', first_seen: upd, last_seen: upd, updated_at: upd,
  });
}
const P = (c, fa, en, country) => ({ country, city: c, name_fa: fa, name_en: en });
for (let i = 0; i < Math.max(4, N / 10); i++) {
  const toIran = i % 2 === 0;
  const a = i % 3 === 0 ? P('Toronto', 'تورنتو', 'Toronto', 'CA') : P('Berlin', 'برلین', 'Berlin', 'DE');
  const b = P('Tehran', 'تهران', 'Tehran', 'IR');
  courier.push({ id: 500 + i, type: i % 4 === 0 ? 'DEMAND' : 'SUPPLY', state: i % 5 === 4 ? 'closed' : 'active', origin: toIran ? a : b, stops: [toIran ? b : a],
    date: '2027-01-10', date_kind: 'departure', capacity_kg: 20, weight_kg: 5, categories: [], created_at: NOW, updated_at: new Date(Date.parse(NOW) - i * 86400000).toISOString() });
}
writeFileSync(out, JSON.stringify({ generated_at: NOW, housing, courier }, null, 1));
console.log(`[fixture] ${housing.length} housing, ${courier.length} courier -> ${out}`);
