import { useSyncExternalStore } from "react";

/** The width below which the page is laid out for a phone; the stylesheets use the same one. */
const phone = window.matchMedia("(width < 720px)");

function follow(onChange: () => void): () => void {
  phone.addEventListener("change", onChange);
  return () => phone.removeEventListener("change", onChange);
}

/** Whether the window is phone-sized now, followed as it is turned or resized. */
export function usePhone(): boolean {
  return useSyncExternalStore(follow, () => phone.matches);
}
