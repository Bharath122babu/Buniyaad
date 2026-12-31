import { render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider, createMemoryRouter } from "react-router-dom";

import { routes } from "../app/routes";
import { initI18n } from "../lib/i18n";
import { useSession } from "../lib/session";

export function renderAt(path: string, lang: "hi" | "en" = "en") {
  initI18n(lang);
  useSession.setState({ token: "t", businessId: "b_1", founderId: "f_1", language: lang });
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}
