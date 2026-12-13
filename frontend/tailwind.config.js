/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: { neon: "#00e5ff", violet2: "#a855f7" },
      boxShadow: {
        neon: "0 0 24px rgba(0,229,255,.25)",
        violet: "0 0 24px rgba(168,85,247,.30)",
      },
    },
  },
  plugins: [],
};
