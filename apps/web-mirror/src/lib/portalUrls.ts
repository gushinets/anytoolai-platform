import { isLocale, type Locale } from "../i18n";

export function configuredPortalAuthorization(): { url: URL; locale: Locale } | null {
  const configured = process.env.NEXT_PUBLIC_PORTAL_AUTHORIZE_URL;
  if (!configured) return null;

  let url: URL;
  try {
    url = new URL(configured);
  } catch (error) {
    if (error instanceof TypeError) return null;
    throw error;
  }
  const locale = /^\/([^/]+)\/backend\/authorize$/.exec(url.pathname)?.[1];
  if ((url.protocol !== "https:" && !(url.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname))) ||
    url.username || url.password || url.search || url.hash || locale === undefined || !isLocale(locale)) return null;
  return { url, locale };
}

export function portalPaidDenialDestination(productId: string): { href: string; locale: Locale } | null {
  const authorization = configuredPortalAuthorization();
  if (authorization === null) return null;

  const { url, locale } = authorization;
  url.pathname = `/${locale}/products/${encodeURIComponent(productId)}`;
  url.searchParams.set("from", "paid-start-denied");
  return { href: url.href, locale };
}
