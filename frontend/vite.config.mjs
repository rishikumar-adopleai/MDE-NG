import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

function loopback(value) {
  const address = value.toLowerCase().replace(/^::ffff:/, "").replace(/\.$/, "");
  return address === "localhost" || address.endsWith(".localhost") ||
    address === "::1" || address === "[::1]" || address.startsWith("127.");
}

const proxy = {
  "^/api(?:/|\\?|$)": {
    target: process.env.MDE_API_TARGET || "http://127.0.0.1:9090",
    bypass(request) {
      const authority = request.headers.host ?? "";
      const host = authority.replace(/:\d+$/, "");
      // A remote request must not gain the loopback HTTP exception through Vite.
      if (loopback(host) && !loopback(request.socket.remoteAddress ?? "")) return false;
    },
    configure(server) {
      server.on("proxyReq", (outgoing) => {
        for (const name of ["forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto"]) {
          outgoing.removeHeader(name);
        }
      });
    },
  },
};

const developmentHeaders = {
  "Content-Security-Policy": [
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline'",
    "connect-src 'self' ws: wss:",
    "img-src 'self' data: blob:",
    "object-src 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
    "form-action 'self'",
  ].join("; "),
};

export default defineConfig({
  base: "/",
  build: {
    outDir: "dist/client",
  },
  optimizeDeps: {
    include: ["react", "react-dom/client"],
  },
  preview: {
    port: 5173,
    strictPort: true,
    proxy,
    host: "127.0.0.1",
    allowedHosts: ["mdeng-ai.adople.in", "terminal.local"],
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy,
    headers: developmentHeaders,
    host: "127.0.0.1",
    allowedHosts: ["mdeng-ai.adople.in", "terminal.local"],
    warmup: {
      clientFiles: ["./src/main.tsx"],
    },
  },
  plugins: [react()],
});
