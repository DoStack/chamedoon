// Build-time listings for the public listing pages (PDP/PLP).
//
// GET {API_BASE}/api/v1/public/listings/ with the same build-only token as the statistics endpoint.
// The endpoint already strips contact data and raw ad text (backend/web/listings_export.py); this script scrubs again
// and never writes anything else to src/data/listings.json.
//
// Fallbacks (never fewer pages than before):
//   1. endpoint 200            -> use it, remember it as src/data/listings.lastgood.json
//   2. endpoint down / locked  -> last good file on this machine
//   3. nothing                 -> src/data/listings.fixture.json (a tiny committed sample, CI)
// Slugs are frozen: the first slug an id gets is kept in src/data/listings.slugs.json, so a URL never moves
// when the area name of a listing is re-parsed later.
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { API_BASE } from '../site.config.mjs';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const OUT = resolve(root, 'src/data/listings.json');
const LASTGOOD = resolve(root, 'src/data/listings.lastgood.json');
const SLUGS = resolve(root, 'src/data/listings.slugs.json');
const FIXTURE = resolve(root, 'src/data/listings.fixture.json');
const OFFLINE = process.env.STATS_OFFLINE === '1';

async function token() {
  if (process.env.STATS_TOKEN) return process.env.STATS_TOKEN.trim();
  for (const name of ['.env.production.local', '.env.local', '.env']) {
    try {
      const line = (await readFile(resolve(root, name), 'utf8')).split(String.fromCharCode(10)).map((l) => l.trim()).find((l) => l.startsWith('STATS_TOKEN='));
      if (line) return line.slice('STATS_TOKEN='.length).trim();
    } catch {}
  }
  return '';
}

const readJson = async (p) => JSON.parse(await readFile(p, 'utf8'));
const valid = (d) => d && Array.isArray(d.housing) && Array.isArray(d.courier) && d.generated_at;

// Same ASCII slug rule as src/lib/listings.ts (area part only).
// Keep in step with BAD in src/lib/listings.ts: an area name that looks like contact data never reaches a URL.
const BAD = /(@|https?:|www\.|t\.me|telegram|whatsapp|wa\.me|instagram|\+?\d[\d\s().-]{6,}\d|[\w.+-]+\.(?:com|ca|de|ir|org|net)\b)/i;
const asciiSlug = (s) => String(s || '').normalize('NFKD').replace(/[^\x00-\x7f]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32).replace(/-+$/, '');

async function main() {
  let data = null;
  let source = 'fixture';
  if (!OFFLINE) {
    const t = await token();
    if (!t) console.log('[listings] no STATS_TOKEN: endpoint is locked');
    else {
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), 120000);
      try {
        const r = await fetch(`${API_BASE}/api/v1/public/listings/`, { signal: ctl.signal, headers: { 'x-stats-token': t, accept: 'application/json', 'user-agent': 'chamedoon-site-build/1' } });
        if (r.status === 200) {
          const d = await r.json();
          if (valid(d)) { data = d; source = 'endpoint'; console.log(`[listings] endpoint 200: ${d.housing.length} housing, ${d.courier.length} courier`); }
        } else console.log(`[listings] endpoint ${r.status}`);
      } catch (e) { console.log(`[listings] endpoint failed: ${e}`); }
      finally { clearTimeout(timer); }
    }
  }
  if (data) await writeFile(LASTGOOD, JSON.stringify(data));
  else {
    try { data = await readJson(LASTGOOD); source = 'lastgood'; console.log('[listings] using last good listings'); }
    catch { data = await readJson(FIXTURE); source = 'fixture'; console.log('[listings] using committed fixture'); }
  }
  let slugs = {};
  try { slugs = await readJson(SLUGS); } catch {}
  const frozen = slugs.housing || {};
  for (const h of data.housing) {
    const key = String(h.id);
    if (!frozen[key]) frozen[key] = `${h.property_type || 'home'}-${(BAD.test(h.area_en || '') ? '' : asciiSlug(h.area_en)) || 'area'}-${h.id}`;
    h.slug = frozen[key];
  }
  await writeFile(SLUGS, JSON.stringify({ housing: frozen }));
  await mkdir(dirname(OUT), { recursive: true });
  await writeFile(OUT, JSON.stringify({ ...data, source }));
}
main().catch((e) => { console.error(e); process.exit(1); });
