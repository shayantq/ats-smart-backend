import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes("/node_modules/")) return;
          if (/\/(react|react-dom|scheduler|react-is)\//.test(id)) return "react-core";
          if (/\/(recharts|d3-[^/]+|victory-vendor)\//.test(id)) return "charts";
          if (/\/(@bufbuild|@livekit|sdp-transform|webrtc-adapter)\//.test(id)) return "rtc-protocol";
        },
      },
    },
  },
});
