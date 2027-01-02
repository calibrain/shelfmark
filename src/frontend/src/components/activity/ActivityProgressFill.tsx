import { STATUS_BADGE_STYLES, getProgressConfig } from './activityStyles';
import type { ActivityVisualStatus } from './activityTypes';

interface ActivityProgressFillProps {
  status: ActivityVisualStatus;
  progress?: number;
}

/** The animated progress fill shared by Activity status badges and search-card action bars. */
export const ActivityProgressFill = ({ status, progress }: ActivityProgressFillProps) => {
  const badgeStyle = STATUS_BADGE_STYLES[status];
  if (!badgeStyle.fillColor) {
    return null;
  }
  const { percent } = getProgressConfig(status, progress);

  return (
    <span
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 overflow-hidden rounded-[inherit]"
    >
      <span
        className="absolute inset-y-0 left-0 overflow-hidden transition-[width] duration-300"
        style={{ width: `${percent}%` }}
      >
        <span className="absolute inset-0" style={{ backgroundColor: badgeStyle.fillColor }} />
        <span
          className="activity-wave absolute inset-0 opacity-30"
          style={{
            background:
              'linear-gradient(90deg, transparent 0%, rgba(255, 255, 255, 0.55) 50%, transparent 100%)',
            backgroundSize: '200% 100%',
          }}
        />
      </span>
    </span>
  );
};
