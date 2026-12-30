/**
 * Call it before an action that removes or disables the control in use: the function it returns gives the keyboard
 * back to that control, or to `fallback` when it is gone. Without it the next Tab starts again from the top.
 */
export function holdFocus(fallback: () => HTMLElement | null | undefined): () => void {
  const from = document.activeElement;
  return () => {
    setTimeout(() => {
      if (document.activeElement && document.activeElement !== document.body) return;
      const same = from instanceof HTMLElement && from !== document.body && from.isConnected && !from.matches(":disabled");
      (same ? from : fallback())?.focus({ preventScroll: !same });
    }, 0);
  };
}
