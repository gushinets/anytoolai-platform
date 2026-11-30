export function configuredPortalAuthorizationUrl(): URL | null {
  const configured = process.env.NEXT_PUBLIC_PORTAL_AUTHORIZE_URL;
  if (!configured) return null;

  let url: URL;
  try {
    url = new URL(configured);
  } catch (error) {
    if (error instanceof TypeError) return null;
    throw error;
  }
  if ((url.protocol !== "https:" && !(url.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname))) ||
    url.username || url.password || url.search || url.hash || !/^\/(en|fr|it|de|es|ru|pt)\/backend\/authorize$/.test(url.pathname)) return null;
  return url;
}

export function portalPaidDenialUrl(productId: string): string | null {
  const url = configuredPortalAuthorizationUrl();
  if (url === null) return null;
  const locale = url.pathname.split("/")[1];
  url.pathname = `/${locale}/products/${encodeURIComponent(productId)}`;
  url.searchParams.set("from", "paid-start-denied");
  return url.href;
}
