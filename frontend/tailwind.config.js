/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: { gblue: "#1a73e8", gtext: "#202124", gmuted: "#5f6368", gline: "#dadce0" },
      fontFamily: { sans: ["Roboto", '"Segoe UI"', "system-ui", "-apple-system", "Arial", "sans-serif"] },
    },
  },
  plugins: [],
};
