# Intake browser smoke

Run from `frontend`:

```sh
npm ci
npx playwright-core install chromium
npm run build
npm run test:smoke
```

The pinned Playwright version selects the Chromium revision and reuses it when cached.
The smoke test serves the production build and mocks API responses inside the browser.
