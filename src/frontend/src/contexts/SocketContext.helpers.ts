import type { Socket } from 'socket.io-client';

interface EngineTransportError extends Error {
  type?: unknown;
  description?: unknown;
  context?: unknown;
}

interface SocketLifecycleCallbacks {
  onConnect: (transportName: string) => void;
  onDisconnect: (reason: string) => void;
  onConnectError: (err: Error, stoppedReconnecting: boolean) => void;
}

const getTransportHttpStatus = (error: EngineTransportError): number | null => {
  if (typeof error.description === 'number') {
    return error.description;
  }

  if (typeof error.context === 'object' && error.context !== null && 'status' in error.context) {
    const { status } = error.context as { status?: unknown };
    if (typeof status === 'number') {
      return status;
    }
  }

  return null;
};

/**
 * Returns true when an Engine.IO HTTP polling request fails with HTTP 400
 * (for example, when a browser extension or proxy strips the `sid` parameter).
 */
const isUnrecoverablePollingBadRequest = (error: Error): boolean => {
  const transportError = error as EngineTransportError;
  if (transportError.type !== 'TransportError') {
    return false;
  }

  return getTransportHttpStatus(transportError) === 400;
};

const MAX_CONSECUTIVE_POLLING_BAD_REQUESTS = 3;

export const attachSocketLifecycle = (
  socket: Socket,
  callbacks: SocketLifecycleCallbacks,
): void => {
  let consecutiveBadRequests = 0;

  socket.on('connect', () => {
    consecutiveBadRequests = 0;
    callbacks.onConnect(socket.io.engine.transport.name);
  });

  socket.on('disconnect', (reason) => {
    callbacks.onDisconnect(reason);
  });

  socket.on('connect_error', (err) => {
    let stoppedReconnecting = false;
    if (isUnrecoverablePollingBadRequest(err)) {
      consecutiveBadRequests += 1;
      if (consecutiveBadRequests >= MAX_CONSECUTIVE_POLLING_BAD_REQUESTS) {
        stoppedReconnecting = true;
        socket.disconnect();
      }
    } else {
      consecutiveBadRequests = 0;
    }
    callbacks.onConnectError(err, stoppedReconnecting);
  });
};
