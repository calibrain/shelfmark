import type { CSSProperties } from 'react';
import { useState } from 'react';

import type { ButtonStateInfo } from '../types';
import { ActivityProgressFill } from './activity/ActivityProgressFill';
import { STATUS_BADGE_STYLES, isActiveDownloadStatus } from './activity/activityStyles';
import { CircularProgress } from './shared';

type ButtonSize = 'sm' | 'md';
type ButtonVariant = 'primary' | 'icon';

interface BookDownloadButtonProps {
  buttonState: ButtonStateInfo;
  onDownload: () => Promise<void>;
  size?: ButtonSize;
  fullWidth?: boolean;
  className?: string;
  showIcon?: boolean;
  style?: CSSProperties;
  variant?: ButtonVariant;
  ariaLabel?: string;
}

const sizeClasses: Record<ButtonSize, string> = {
  sm: 'px-2.5 py-1.5 text-xs',
  md: 'px-4 py-2.5 text-sm',
};

const iconVariantSizeClasses: Record<ButtonSize, string> = {
  sm: 'min-h-11 min-w-11 p-2 aspect-square sm:min-h-0 sm:min-w-0 sm:p-1.5',
  md: 'min-h-11 min-w-11 p-2.5 aspect-square sm:min-h-0 sm:min-w-0 sm:p-2',
};

const primaryIconSizes: Record<ButtonSize, string> = {
  sm: 'w-3.5 h-3.5',
  md: 'w-4 h-4',
};

const iconVariantIconSizes: Record<ButtonSize, { mobile: string; desktop: string }> = {
  sm: { mobile: 'w-5 h-5', desktop: 'w-5 h-5' },
  md: { mobile: 'w-6 h-6', desktop: 'w-6 h-6' },
};

const iconVariantProgressSizes: Record<ButtonSize, { mobile: number; desktop: number }> = {
  sm: { mobile: 20, desktop: 20 },
  md: { mobile: 24, desktop: 24 },
};

export const BookDownloadButton = ({
  buttonState,
  onDownload,
  size = 'md',
  fullWidth = false,
  className = '',
  showIcon = false,
  style,
  variant = 'primary',
  ariaLabel,
}: BookDownloadButtonProps) => {
  const [isQueuing, setIsQueuing] = useState(false);
  const isQueuingVisible = isQueuing && buttonState.state === 'download';

  const isCompleted = buttonState.state === 'complete';
  const hasError = buttonState.state === 'error';
  const isBlocked = buttonState.state === 'blocked';
  const isInProgress = ['queued', 'resolving', 'locating', 'downloading'].includes(
    buttonState.state,
  );
  const progressStatus = isActiveDownloadStatus(buttonState.state) ? buttonState.state : null;
  const showProgressBar = Boolean(progressStatus) && variant === 'primary';
  const progressStyle = progressStatus ? STATUS_BADGE_STYLES[progressStatus] : null;
  const isDisabled =
    buttonState.state !== 'download' || isQueuingVisible || isCompleted || isBlocked;
  const displayText = isQueuingVisible ? 'Queuing...' : buttonState.text;
  const showCircularProgress =
    buttonState.state === 'downloading' && buttonState.progress !== undefined;
  const showSpinner = (isInProgress && !showCircularProgress) || isQueuingVisible;
  const isRequestAction = buttonState.state === 'download' && buttonState.text === 'Request';
  const iconVariantActionIconPath = isRequestAction
    ? 'M12 4.5v15m7.5-7.5h-15'
    : 'M3 16.5v2.25A2.25 2.25 0 0 0 5.25 21h13.5A2.25 2.25 0 0 0 21 18.75V16.5M16.5 12 12 16.5m0 0L7.5 12m4.5 4.5V3';
  const primaryActionIconPath = isRequestAction
    ? 'M12 4.5v15m7.5-7.5h-15'
    : 'M12 4v12m0 0l-4-4m4 4 4-4M6 20h12';
  let primaryStateClasses = 'release-sky-primary-control bg-sky-700 text-white';
  if (isCompleted) {
    primaryStateClasses = 'bg-green-600 text-white cursor-not-allowed';
  } else if (hasError) {
    primaryStateClasses = 'bg-red-600 text-white cursor-not-allowed opacity-75';
  } else if (isBlocked) {
    primaryStateClasses = 'bg-gray-500 text-white cursor-not-allowed opacity-70';
  } else if (isInProgress) {
    primaryStateClasses =
      progressStyle && showProgressBar
        ? `relative overflow-hidden ${progressStyle.bg} ${progressStyle.text} cursor-not-allowed disabled:opacity-100`
        : 'bg-gray-500 text-white cursor-not-allowed opacity-75';
  }

  let iconStateClasses = 'release-icon-control text-gray-600 dark:text-gray-200';
  if (isCompleted) {
    iconStateClasses = 'bg-green-600 text-white cursor-not-allowed';
  } else if (hasError) {
    iconStateClasses = 'bg-red-600 text-white cursor-not-allowed opacity-75';
  } else if (isBlocked) {
    iconStateClasses = 'text-gray-400 dark:text-gray-500 cursor-not-allowed opacity-70';
  } else if (isInProgress) {
    iconStateClasses = 'bg-gray-500 text-white cursor-not-allowed opacity-75';
  }

  const stateClasses = variant === 'icon' ? iconStateClasses : primaryStateClasses;
  const widthClasses = variant === 'primary' && fullWidth ? 'w-full' : '';

  const baseClasses =
    variant === 'icon'
      ? 'flex min-h-11 min-w-11 items-center justify-center rounded-full transition-all duration-200 sm:min-h-0 sm:min-w-0 disabled:opacity-80 disabled:cursor-not-allowed focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-sky-500'
      : 'inline-flex min-h-11 items-center justify-center gap-1.5 rounded-sm transition-all duration-200 sm:min-h-0 disabled:opacity-80 disabled:cursor-not-allowed focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-sky-500';

  const sizeClass = variant === 'icon' ? iconVariantSizeClasses[size] : sizeClasses[size];
  const iconSizes = variant === 'icon' ? iconVariantIconSizes[size] : undefined;

  const handleDownload = async () => {
    if (isDisabled) return;
    setIsQueuing(true);
    try {
      await onDownload();
    } catch {
      setIsQueuing(false);
      return;
    }
    setIsQueuing(false);
  };

  const renderStatusIcon = () => {
    if (isCompleted) {
      if (variant === 'icon' && iconSizes) {
        return (
          <>
            <svg
              className={`${iconSizes.mobile} sm:hidden`}
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={1.5}
                d="M5 13l4 4L19 7"
              />
            </svg>
            <svg
              className={`${iconSizes.desktop} hidden sm:block`}
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={1.5}
                d="M5 13l4 4L19 7"
              />
            </svg>
          </>
        );
      }
      return (
        <svg
          className={primaryIconSizes[size]}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 13l4 4L19 7" />
        </svg>
      );
    }

    if (hasError) {
      if (variant === 'icon' && iconSizes) {
        return (
          <>
            <svg
              className={`${iconSizes.mobile} sm:hidden`}
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={1.5}
                d="M6 18L18 6M6 6l12 12"
              />
            </svg>
            <svg
              className={`${iconSizes.desktop} hidden sm:block`}
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={1.5}
                d="M6 18L18 6M6 6l12 12"
              />
            </svg>
          </>
        );
      }
      return (
        <svg
          className={primaryIconSizes[size]}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M6 18L18 6M6 6l12 12"
          />
        </svg>
      );
    }

    if (isBlocked) {
      if (variant === 'icon' && iconSizes) {
        return (
          <>
            <svg
              className={`${iconSizes.mobile} sm:hidden`}
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={1.5}
                d="M16.5 10.5V7.875a4.125 4.125 0 1 0-8.25 0V10.5m-.75 0h9a2.25 2.25 0 0 1 2.25 2.25v6A2.25 2.25 0 0 1 16.5 21h-9a2.25 2.25 0 0 1-2.25-2.25v-6a2.25 2.25 0 0 1 2.25-2.25Z"
              />
            </svg>
            <svg
              className={`${iconSizes.desktop} hidden sm:block`}
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={1.5}
                d="M16.5 10.5V7.875a4.125 4.125 0 1 0-8.25 0V10.5m-.75 0h9a2.25 2.25 0 0 1 2.25 2.25v6A2.25 2.25 0 0 1 16.5 21h-9a2.25 2.25 0 0 1-2.25-2.25v-6a2.25 2.25 0 0 1 2.25-2.25Z"
              />
            </svg>
          </>
        );
      }
      return (
        <svg
          className={primaryIconSizes[size]}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M16.5 10.5V7.875a4.125 4.125 0 1 0-8.25 0V10.5m-.75 0h9a2.25 2.25 0 0 1 2.25 2.25v6A2.25 2.25 0 0 1 16.5 21h-9a2.25 2.25 0 0 1-2.25-2.25v-6a2.25 2.25 0 0 1 2.25-2.25Z"
          />
        </svg>
      );
    }

    if (showCircularProgress) {
      if (variant === 'icon') {
        const progressSize = iconVariantProgressSizes[size].mobile;
        return <CircularProgress progress={buttonState.progress} size={progressSize} />;
      }
      return <CircularProgress progress={buttonState.progress} size={size === 'sm' ? 12 : 16} />;
    }

    if (showSpinner) {
      if (variant === 'icon' && iconSizes) {
        return (
          <div
            className={`${iconSizes.mobile} animate-spin rounded-full border-2 border-current border-t-transparent`}
          />
        );
      }
      const spinnerClass = size === 'sm' ? 'w-3 h-3' : 'w-4 h-4';
      return (
        <div
          className={`${spinnerClass} animate-spin rounded-full border-2 border-current border-t-transparent`}
        />
      );
    }

    if (variant === 'icon' && iconSizes) {
      return (
        <>
          <svg
            className={`${iconSizes.mobile} sm:hidden`}
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={1.5}
              d={iconVariantActionIconPath}
            />
          </svg>
          <svg
            className={`${iconSizes.desktop} hidden sm:block`}
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={1.5}
              d={iconVariantActionIconPath}
            />
          </svg>
        </>
      );
    }

    return null;
  };

  return (
    <button
      type="button"
      className={`${baseClasses} ${sizeClass} ${stateClasses} ${widthClasses} ${className}`.trim()}
      onClick={() => void handleDownload()}
      disabled={isDisabled || isInProgress}
      data-action="download"
      style={style}
      aria-label={ariaLabel ?? displayText}
    >
      {showProgressBar && progressStatus && (
        <ActivityProgressFill status={progressStatus} progress={buttonState.progress} />
      )}

      {variant === 'primary' &&
        showIcon &&
        !showProgressBar &&
        !isCompleted &&
        !hasError &&
        !showCircularProgress &&
        !showSpinner && (
          <svg
            className={primaryIconSizes[size]}
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d={primaryActionIconPath}
            />
          </svg>
        )}

      {variant === 'primary' && (
        <span className="download-button-text relative max-w-full truncate">{displayText}</span>
      )}
      {variant === 'icon' && <span className="sr-only">{ariaLabel ?? displayText}</span>}

      {!showProgressBar && renderStatusIcon()}
    </button>
  );
};
