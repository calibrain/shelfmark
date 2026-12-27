import type { CSSProperties } from 'react';
import { useState } from 'react';

import { withBasePath } from '../../utils/basePath';

interface UserAvatarProps {
  path?: string | null;
  initials: string;
  className: string;
  style?: CSSProperties;
}

/** A round picture of a user, or their initials when there is none or it does not load. */
export const UserAvatar = ({ path, initials, className, style }: UserAvatarProps) => {
  const [failedPath, setFailedPath] = useState<string | null>(null);
  const shown = path && path !== failedPath ? path : null;

  return (
    <span
      className={`flex shrink-0 items-center justify-center overflow-hidden rounded-full ${className}`}
      style={style}
    >
      {shown ? (
        <img
          src={withBasePath(shown)}
          alt=""
          className="h-full w-full object-cover"
          onError={() => setFailedPath(shown)}
        />
      ) : (
        initials
      )}
    </span>
  );
};
