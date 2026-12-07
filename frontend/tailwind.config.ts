import type { Config } from "tailwindcss";

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      boxShadow: {
        panel: "var(--cf-shadow-panel)",
      },
    },
  },
  plugins: [],
} satisfies Config;
