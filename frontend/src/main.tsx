import "@fontsource-variable/fraunces/full.css";
import "@fontsource-variable/figtree";
import "./styles/base.css";
import "./styles/header.css";
import "./styles/cards.css";
import "./styles/map.css";
import "./styles/hour.css";
import "./styles/states.css";
import "./styles/trace.css";
import "./styles/views.css";
import "./styles/marks.css";
import "./styles/scores.css";
import "./styles/design.css";
import "./styles/writeup.css";
import "./styles/phone.css";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App.tsx";

const queries = new QueryClient({
  defaultOptions: {
    // The page reads a record that changes at most once an hour; a failed read is
    // shown with its reason rather than retried quietly.
    queries: { staleTime: 60_000, retry: false, refetchOnWindowFocus: false },
  },
});

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <QueryClientProvider client={queries}>
        <App />
      </QueryClientProvider>
    </StrictMode>,
  );
}
