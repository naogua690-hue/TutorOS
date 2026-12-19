import { useLayoutEffect, useRef } from "react";

const levels = [];

export function useEscapeBack(active, back, priority = 0) {
  const action = useRef(back);
  useLayoutEffect(() => { action.current = back; }, [back]);
  useLayoutEffect(() => {
    if (!active) return;
    const level = { back: () => action.current(), priority };
    levels.push(level);
    return () => levels.splice(levels.indexOf(level), 1);
  }, [active, priority]);
}

export function handleEscape(event, back) {
  if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
  // The browser dismisses the topmost native dialog or popover.
  if (document.querySelector("dialog[open]") ||
      (CSS.supports("selector(:popover-open)") && document.querySelector(":popover-open"))) return;
  if (event.target instanceof HTMLElement && (event.target.matches("textarea") || event.target.isContentEditable)) return;
  const level = levels.reduce((top, next) => !top || next.priority >= top.priority ? next : top, null);
  event.preventDefault();
  if (level) level.back();
  else back();
}
