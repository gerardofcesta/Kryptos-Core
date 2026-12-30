/** @type {import('tailwindcss').Config} */
const path = require("node:path");
const kcPreset = require(path.resolve(__dirname, "src/ui-kit/tailwind.preset.js"));

module.exports = {
  presets: [kcPreset],
  content: [
    "./index.html",
    "./src/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {},
  },
  plugins: [],
};
