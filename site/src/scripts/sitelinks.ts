// Tag every bot / Mini App link with the page it sits on, so the backend can count site -> bot per page (Pulse web page).
//   bot link without a start           -> ?start=site_<page>
//   start=site                         -> start=site_<page>
//   ..._src-site (city, alert, post)   -> ..._src-site-<page>
// The backend reads both forms as the source `site-<page>` (backend/home/entry.py source_of). Telegram allows
// letters, digits, _ and - in a start parameter, at most 64 chars; home.deeplink allows a src tag of 24 chars, so the
// page key is at most 19.
const BOTS = /^https:\/\/t\.me\/(chamedoon_home_bot|chamedoon_courier_bot)(\/[a-z0-9_]{1,32})?\/?$/i;

export function pageKey(pathname: string): string {
  const parts = pathname
    .toLowerCase()
    .split('/')
    .filter((part) => part && part !== 'fa' && part !== 'en' && !part.endsWith('.html'));
  const key = parts
    .slice(0, 2)
    .join('-')
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 19)
    .replace(/-$/, '');
  return key || 'home';
}

export function tagLink(href: string, page: string): string {
  let url: URL;
  try {
    url = new URL(href);
  } catch {
    return href;
  }
  if (!BOTS.test(url.origin + url.pathname)) return href;
  const start = url.searchParams.get('start');
  const startapp = url.searchParams.get('startapp');
  if (start === null && startapp === null) {
    url.searchParams.set('start', `site_${page}`);
  } else if (start === 'site') {
    url.searchParams.set('start', `site_${page}`);
  } else if (start && /_src-site$/.test(start) && start.length + page.length < 64) {
    url.searchParams.set('start', `${start}-${page}`);
  } else if (startapp && /_src-site$/.test(startapp) && startapp.length + page.length < 64) {
    url.searchParams.set('startapp', `${startapp}-${page}`);
  } else {
    return href;
  }
  return url.toString();
}

export function tagSiteLinks(doc: Document = document): void {
  const page = pageKey(doc.location.pathname);
  doc.querySelectorAll<HTMLAnchorElement>('a[href^="https://t.me/chamedoon_"]').forEach((a) => {
    const next = tagLink(a.href, page);
    if (next !== a.href) a.href = next;
  });
}
