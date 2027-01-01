import React from "react";
import ReactDOM from "react-dom/client";
import { Provider } from "react-redux";
import { QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import PoolConsentPage from "./pages/PoolConsentPage";
import { store } from "./store/store";
import { queryClient } from "./services/queryClient";
import "./index.css";
import "./workspace.css";
import "./refinement.css";
import "./final.css";
import "./graphite.css";
import "./workspace-layout.css";
import { startThemeSync } from "./store/themeSync";
const stopThemeSync = startThemeSync(store);
if (import.meta.hot) import.meta.hot.dispose(stopThemeSync);

const consentPage = /^\/talent-consent\/?$/.test(location.pathname);
const token = consentPage ? location.hash.slice(1) : "";
if (consentPage) history.replaceState(null, "", location.pathname);
ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    {consentPage ? (
      <PoolConsentPage token={token} base={import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1"} />
    ) : (
      <Provider store={store}>
        <QueryClientProvider client={queryClient}>
          <App />
        </QueryClientProvider>
      </Provider>
    )}
  </React.StrictMode>,
);
