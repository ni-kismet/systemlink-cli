import { lazy, Suspense, useEffect, useState } from "react";
import {
  createHashHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
} from "@tanstack/react-router";
import { NimbleAnchor } from "@ni/nimble-react/anchor";
import { NimbleSpinner } from "@ni/nimble-react/spinner";
import { NimbleThemeProvider } from "@ni/nimble-react/theme-provider";
import { NimbleSwitch } from "@ni/nimble-react/switch";
import type { Theme } from "@ni/nimble-react/theme-provider";
import { observeTheme } from "./core/systemlink/theme";

const BulkEditPage = lazy(() => import("./bulk-edit-page"));
const TopLevelTablePage = lazy(() => import("./top-level-table-page"));
const DetailPage = lazy(() => import("./detail-page"));
const MasterDetailPage = lazy(() => import("./master-detail-page"));

function Shell(): React.JSX.Element {
  const [theme, setTheme] = useState<Theme>("light");
  useEffect(() => observeTheme(setTheme, {{THEME_SYNC_ENABLED}}), []);
  return (
    <NimbleThemeProvider theme={theme}>
      <main>
        <nav aria-label="Main navigation">
          <NimbleSwitch
            checked={theme === "dark"}
            onChange={(event) => {
              const dark = event.target.checked;
              // Ignore change events from syncing `checked` to a shell theme such as `color`.
              setTheme((current) =>
                dark === (current === "dark") ? current : dark ? "dark" : "light",
              );
            }}
          >
            Dark theme
          </NimbleSwitch>
          <NimbleAnchor href="#/">Overview</NimbleAnchor>
          <NimbleAnchor href="#/bulk-edit">Bulk Edit</NimbleAnchor>
          <NimbleAnchor href="#/top-level-table">Top-level Table</NimbleAnchor>
          <NimbleAnchor href="#/detail">Detail</NimbleAnchor>
          <NimbleAnchor href="#/master-detail">Master Detail</NimbleAnchor>
        </nav>
        <Suspense fallback={<NimbleSpinner aria-label="Loading page" />}>
          <Outlet />
        </Suspense>
      </main>
    </NimbleThemeProvider>
  );
}

function Overview(): React.JSX.Element {
  return (
    <section>
      <h1>SystemLink WebApp</h1>
      <p>React, TanStack Router, and Nimble, ready for a hosted SystemLink workflow.</p>
      <p>The example pages use in-memory demo data and make no server calls.</p>
    </section>
  );
}

const rootRoute = createRootRoute({ component: Shell });
const overviewRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  component: Overview,
});
const bulkEditRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/bulk-edit",
  component: () => <BulkEditPage />,
});
const topLevelTableRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/top-level-table",
  component: () => <TopLevelTablePage />,
});
const detailRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/detail",
  component: () => <DetailPage />,
});
const masterDetailRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/master-detail",
  component: () => <MasterDetailPage />,
});
export const router = createRouter({
  routeTree: rootRoute.addChildren([
    overviewRoute,
    bulkEditRoute,
    topLevelTableRoute,
    detailRoute,
    masterDetailRoute,
  ]),
  history: createHashHistory(),
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
