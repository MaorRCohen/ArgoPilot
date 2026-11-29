This is a [Next.js](https://nextjs.org) project bootstrapped with [`create-next-app`](https://nextjs.org/docs/app/api-reference/cli/create-next-app).

## End-to-end tests (Playwright)

The browser tests start the whole stack themselves: registry, weather, planner and frontend, on ports 18000 to 18003 and 13000. Open-Meteo is a stub, and the registry runs on a temp copy of the demo data. Your own services and `registry.db` are not used.

Before the first run, install the Python dependencies of the three services (`uv sync --locked` in `services/registry-service`, `services/weather-service` and `services/planner-service`). Then, in this folder, with Node 26.13.1 (`.nvmrc`):

```bash
npm ci
npx playwright install chromium     # once
npm run test:e2e                    # or: npx playwright test --ui
```

The first run builds the frontend, so it takes a few minutes. Each server writes its log to `e2e-logs/`. After a failure, `npx playwright show-report` opens the report, and `test-results/` holds the traces.

## Getting Started

First, run the development server:

```bash
npm run dev
# or
yarn dev
# or
pnpm dev
# or
bun dev
```

Open [http://localhost:3000](http://localhost:3000) with your browser to see the result.

You can start editing the page by modifying `app/page.tsx`. The page auto-updates as you edit the file.

This project uses [`next/font`](https://nextjs.org/docs/app/building-your-application/optimizing/fonts) to automatically optimize and load [Geist](https://vercel.com/font), a new font family for Vercel.

## Learn More

To learn more about Next.js, take a look at the following resources:

- [Next.js Documentation](https://nextjs.org/docs) - learn about Next.js features and API.
- [Learn Next.js](https://nextjs.org/learn) - an interactive Next.js tutorial.

You can check out [the Next.js GitHub repository](https://github.com/vercel/next.js) - your feedback and contributions are welcome!

## Deploy on Vercel

The easiest way to deploy your Next.js app is to use the [Vercel Platform](https://vercel.com/new?utm_medium=default-template&filter=next.js&utm_source=create-next-app&utm_campaign=create-next-app-readme) from the creators of Next.js.

Check out our [Next.js deployment documentation](https://nextjs.org/docs/app/building-your-application/deploying) for more details.
