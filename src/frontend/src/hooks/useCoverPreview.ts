import { useState } from 'react';

export function useCoverPreview(preview?: string) {
  const [load, setLoad] = useState({ preview, failed: false });
  if (load.preview !== preview) {
    setLoad({ preview, failed: false });
  }

  return {
    coverPreview: load.preview === preview && load.failed ? undefined : preview,
    onCoverError: () => setLoad({ preview, failed: true }),
  };
}
