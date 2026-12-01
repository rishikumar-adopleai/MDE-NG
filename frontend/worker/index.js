const documentPolicy = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "object-src 'none'",
  "base-uri 'none'",
  "frame-ancestors 'none'",
  "form-action 'self'",
].join("; ");

function protectDocument(response) {
  if (!response.headers.get("Content-Type")?.toLowerCase().startsWith("text/html")) return response;
  const headers = new Headers(response.headers);
  headers.set("Content-Security-Policy", documentPolicy);
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set("X-Frame-Options", "DENY");
  headers.set("Referrer-Policy", "no-referrer");
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}

export default {
  async fetch(request, env) {
    const response = await env.ASSETS.fetch(request);
    const acceptsHtml = request.headers.get("accept")?.includes("text/html");
    const indexUrl = new URL(request.url);
    const isApi = indexUrl.pathname === "/api" || indexUrl.pathname.startsWith("/api/");

    if (isApi) return response;
    if (response.status !== 404 || !acceptsHtml || !["GET", "HEAD"].includes(request.method)) {
      return protectDocument(response);
    }

    indexUrl.pathname = "/index.html";
    indexUrl.search = "";
    return protectDocument(await env.ASSETS.fetch(new Request(indexUrl, request)));
  },
};
