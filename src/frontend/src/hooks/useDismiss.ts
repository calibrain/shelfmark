import { useEffect, useEffectEvent, type RefObject } from 'react';

export const useDismiss = (
  isOpen: boolean,
  refs: RefObject<HTMLElement | null>[],
  onClose: () => void,
  ignoreSelector?: string,
) => {
  const handlePointerDown = useEffectEvent((event: MouseEvent) => {
    const target = event.target;
    if (!(target instanceof Node)) {
      return;
    }

    if (refs.some((ref) => ref.current?.contains(target))) {
      return;
    }

    // Floating panels opened from inside this one (portalled option lists) are part of it.
    if (ignoreSelector && target instanceof Element && target.closest(ignoreSelector)) {
      return;
    }

    onClose();
  });

  const handleEscape = useEffectEvent((event: KeyboardEvent) => {
    if (event.key !== 'Escape') {
      return;
    }
    // Let an open floating panel close first; the next Escape closes this one.
    if (ignoreSelector && document.querySelector(ignoreSelector)) {
      return;
    }
    onClose();
  });

  useEffect(() => {
    if (!isOpen) {
      return undefined;
    }

    const handleClickOutside = (event: MouseEvent) => handlePointerDown(event);
    const handleKeyDown = (event: KeyboardEvent) => handleEscape(event);

    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);

    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [isOpen]);
};
