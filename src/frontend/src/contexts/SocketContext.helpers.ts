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

export const attachSocketLifecycle = (
  socket: Socket,
  callbacks: SocketLifecycleCallbacks,
): void => {
  socket.on('connect', () => {
    callbacks.onConnect(socket.io.engine.transport.name);
  });

  socket.on('disconnect', (reason) => {
    callbacks.onDisconnect(reason);
  });

  socket.on('connect_error', (err) => {
    const stoppedReconnecting = isUnrecoverablePollingBadRequest(err);
    if (stoppedReconnecting) {
      socket.disconnect();
    }
    callbacks.onConnectError(err, stoppedReconnecting);
  });
};
