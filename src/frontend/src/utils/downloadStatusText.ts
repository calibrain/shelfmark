export const activeStatusText = (
  statusMessage: string | null | undefined,
  fallback: string,
): string => {
  const message = statusMessage?.trim();
  return message ? message : fallback;
};
