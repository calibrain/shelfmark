import type { CSSProperties } from 'react';

interface SwipeDownGrabberProps {
  label: string;
  onDismiss: () => void;
  style?: CSSProperties;
}

/** Mobile swipe-down affordance shared by full-height panels. */
export const SwipeDownGrabber = ({ label, onDismiss, style }: SwipeDownGrabberProps) => (
  <button
    type="button"
    onClick={onDismiss}
    aria-label={label}
    style={style}
    className="absolute top-0 left-1/2 z-10 inline-flex h-6 w-16 -translate-x-1/2 items-start justify-center rounded-full pt-1.5 transition-none after:absolute after:inset-x-0 after:-top-1 after:h-11 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 sm:hidden"
  >
    <span aria-hidden="true" className="h-1 w-9 rounded-full bg-(--text)/25" />
  </button>
);
