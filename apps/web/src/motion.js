import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

/**
 * Shared motion helpers. Everything here is purely presentational and
 * feature-detected: in browsers (or test environments like jsdom) that lack
 * an API, the helper falls back to doing the plain, un-animated thing.
 */

export function prefersReducedMotion() {
  try {
    return typeof window !== "undefined"
      && !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

/**
 * Runs a state update inside a same-document View Transition when the
 * browser supports it, so page switches cross-fade/slide instead of jumping.
 * Falls back to calling `update()` directly (unsupported browser, reduced
 * motion, or any error), so navigation itself never depends on it.
 */
export function withViewTransition(update) {
  const canAnimate = typeof document !== "undefined"
    && typeof document.startViewTransition === "function"
    && !prefersReducedMotion();
  if (!canAnimate) {
    update();
    return;
  }
  let ran = false;
  const run = () => {
    if (ran) return;
    ran = true;
    flushSync(update);
  };
  try {
    const vt = document.startViewTransition(run);
    // If the transition is skipped/aborted before the callback runs, still apply the update.
    vt?.finished?.catch?.(() => {}).finally?.(run);
  } catch {
    run();
  }
}

/**
 * Cursor "spotlight": records the pointer position relative to the hovered
 * `.panel`/`.card` as CSS custom properties (--mx/--my) that motion.css
 * turns into a soft radial glow. One passive document listener, throttled to
 * animation frames; disabled for touch-only devices and reduced motion.
 */
export function useSpotlight() {
  useEffect(() => {
    if (typeof window === "undefined" || prefersReducedMotion()) return undefined;
    if (!window.matchMedia?.("(hover: hover)").matches) return undefined;
    let frame = 0;
    let last = null;
    const onMove = (e) => {
      last = e;
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        const el = last?.target?.closest?.(".panel, .card");
        if (!el) return;
        const r = el.getBoundingClientRect();
        el.style.setProperty("--mx", `${Math.round(last.clientX - r.left)}px`);
        el.style.setProperty("--my", `${Math.round(last.clientY - r.top)}px`);
      });
    };
    document.addEventListener("pointermove", onMove, { passive: true });
    return () => {
      document.removeEventListener("pointermove", onMove);
      if (frame) cancelAnimationFrame(frame);
    };
  }, []);
}

/**
 * True once the element has scrolled into view (and stays true). Used to start
 * decorative draw-in animations only when they can be seen. Without
 * IntersectionObserver it reports `true` immediately, so content is never
 * left hidden.
 */
export function useInView({ rootMargin = "0px 0px -10% 0px" } = {}) {
  const ref = useRef(null);
  const [inView, setInView] = useState(
    () => typeof window === "undefined" || typeof window.IntersectionObserver !== "function"
  );
  useEffect(() => {
    if (inView) return undefined;
    const el = ref.current;
    if (!el) return undefined;
    const io = new window.IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setInView(true);
        io.disconnect();
      }
    }, { rootMargin });
    io.observe(el);
    return () => io.disconnect();
  }, [inView, rootMargin]);
  return [ref, inView];
}
