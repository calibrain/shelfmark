const RIPPLE_TARGET_SELECTOR =
  'button, [role="button"], [role="tab"], [role="option"], [role="menuitem"], [data-ripple]';

const RIPPLE_DURATION_MS = 320;

const prefersReducedMotion = () =>
  typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const handlePointerDown = (event: PointerEvent) => {
  if (event.pointerType === 'mouse' && event.button !== 0) {
    return;
  }
  if (prefersReducedMotion()) {
    return;
  }
  const target = event.target instanceof Element ? event.target : null;
  const control = target?.closest<HTMLElement>(RIPPLE_TARGET_SELECTOR);
  if (!control) {
    return;
  }
  if (
    control.hasAttribute('disabled') ||
    control.getAttribute('aria-disabled') === 'true' ||
    control.hasAttribute('data-no-ripple')
  ) {
    return;
  }
  const rect = control.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) {
    return;
  }
  // Skip full-screen backdrops and other huge surfaces.
  if (rect.width * rect.height > window.innerWidth * window.innerHeight * 0.35) {
    return;
  }

  const computed = getComputedStyle(control);
  const localX = event.clientX - rect.left;
  const localY = event.clientY - rect.top;
  const radius = Math.ceil(
    Math.hypot(Math.max(localX, rect.width - localX), Math.max(localY, rect.height - localY)) * 2,
  );

  const layer = document.createElement('span');
  layer.className = 'ui-ripple-layer';
  layer.setAttribute('aria-hidden', 'true');
  layer.style.cssText = [
    'position:fixed',
    `left:${rect.left}px`,
    `top:${rect.top}px`,
    `width:${rect.width}px`,
    `height:${rect.height}px`,
    `border-radius:${computed.borderRadius}`,
    'overflow:hidden',
    'pointer-events:none',
    'z-index:2000',
    `color:${computed.color}`,
  ].join(';');

  const wave = document.createElement('span');
  wave.className = 'ui-ripple-wave';
  wave.style.cssText = [
    'position:absolute',
    `left:${localX - radius / 2}px`,
    `top:${localY - radius / 2}px`,
    `width:${radius}px`,
    `height:${radius}px`,
    'border-radius:50%',
    'background:currentColor',
    'opacity:0.18',
    `animation:ui-ripple ${RIPPLE_DURATION_MS}ms cubic-bezier(0.2, 0, 0, 1) forwards`,
  ].join(';');

  const pointerId = event.pointerId;
  layer.appendChild(wave);
  document.body.appendChild(layer);

  let cleanupTimer: number | undefined;
  const cleanup = () => {
    layer.remove();
    window.removeEventListener('scroll', cleanup, true);
    document.removeEventListener('pointercancel', handlePointerCancel, true);
    if (cleanupTimer !== undefined) {
      window.clearTimeout(cleanupTimer);
      cleanupTimer = undefined;
    }
  };
  const handlePointerCancel = (cancelEvent: PointerEvent) => {
    if (cancelEvent.pointerId === pointerId) {
      cleanup();
    }
  };
  window.addEventListener('scroll', cleanup, true);
  document.addEventListener('pointercancel', handlePointerCancel, true);
  cleanupTimer = window.setTimeout(cleanup, RIPPLE_DURATION_MS + 200);
  wave.addEventListener('animationend', cleanup, { once: true });
};

export const initRipple = () => {
  if (typeof document === 'undefined') {
    return;
  }
  document.addEventListener('pointerdown', handlePointerDown, { passive: true });
};
