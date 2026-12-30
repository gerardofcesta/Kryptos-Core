import React from "react";

/** The mark of Kryptos Core: the path of the data that ends on a passage. */
export const Mark: React.FC = () => (
  <svg viewBox="0 0 64 64" aria-hidden="true">
    <rect width="64" height="64" rx="16" fill="var(--kc-fg)" />
    <path d="M0 22h24l16 20h6" fill="none" stroke="var(--kc-bg)" strokeWidth="6" />
    <rect x="42" y="35" width="14" height="14" rx="3" fill="var(--evidence)" />
  </svg>
);
