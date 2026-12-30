/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: ["class", '[data-theme="dark"]'],
  theme: {
    extend: {
      fontFamily: {
        sans: ["var(--kc-font-sans)"],
        mono: ["var(--kc-font-mono)"],
      },
      colors: {
        bg: "var(--kc-bg)",
        surface: {
          DEFAULT: "var(--kc-surface)",
          muted: "var(--kc-surface-muted)",
          elevated: "var(--kc-surface-elevated)",
        },
        fg: {
          DEFAULT: "var(--kc-fg)",
          muted: "var(--kc-fg-muted)",
          subtle: "var(--kc-fg-subtle)",
        },
        border: {
          DEFAULT: "var(--kc-border)",
          strong: "var(--kc-border-strong)",
        },
        primary: {
          DEFAULT: "var(--kc-primary)",
          hover: "var(--kc-primary-hover)",
          fg: "var(--kc-primary-fg)",
        },
        success: {
          DEFAULT: "var(--kc-success)",
          bg: "var(--kc-success-bg)",
        },
        warning: {
          DEFAULT: "var(--kc-warning)",
          bg: "var(--kc-warning-bg)",
        },
        danger: {
          DEFAULT: "var(--kc-danger)",
          hover: "var(--kc-danger-hover)",
          bg: "var(--kc-danger-bg)",
        },
        info: {
          DEFAULT: "var(--kc-info)",
          bg: "var(--kc-info-bg)",
        },
        ai: {
          DEFAULT: "var(--kc-ai)",
          bg: "var(--kc-ai-bg)",
        },
      },
      borderRadius: {
        sm: "var(--kc-radius-sm)",
        md: "var(--kc-radius-md)",
        lg: "var(--kc-radius-lg)",
        pill: "var(--kc-radius-pill)",
      },
      boxShadow: {
        "kc-sm": "var(--kc-shadow-sm)",
        "kc-md": "var(--kc-shadow-md)",
      },
    },
  },
};
