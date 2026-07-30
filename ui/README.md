# Prism console (React + TypeScript + Vite + Tailwind)

Source for the ops console the gateway serves at `GET /console`.

```bash
npm ci
npm run dev     # dev server; proxies /admin and /health to http://localhost:8080
npm run build   # writes ../prism/console/dist — commit the result
```

- `PRISM_API_URL=http://localhost:8090 npm run dev` points the dev proxy at a
  gateway on another port. The proxy is dev-only: the built app is served by
  the gateway itself and calls same-origin `/admin`.
- `base: "/console/"` matches the path the gateway mounts (`/console`, assets
  under `/console/assets`).
- The build writes into `../prism/console/dist` on purpose — that directory is
  committed so the gateway (and the Docker image) can serve the console with no
  Node toolchain at run time. CI fails if it is out of date with the sources
  (`git diff --exit-code prism/console/dist`), so **run `npm run build` before
  committing any change under `ui/`**.

Pages: Overview (stat cards + 30-day chart), Keys (create/edit/disable, one-time
key reveal), Logs (filters, expandable rows), Cache (hit/miss overall and per key).
Auth is the admin token, entered on the login screen and sent as `X-Admin-Token`.
