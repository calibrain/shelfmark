import type { ReactNode } from 'react';
import { createContext, useContext, useMemo, useState } from 'react';
import type { Socket } from 'socket.io-client';
import { io } from 'socket.io-client';

import { useMountEffect } from '../hooks/useMountEffect';
import { withBasePath } from '../utils/basePath';
import { attachSocketLifecycle } from './SocketContext.helpers';

interface SocketContextValue {
  socket: Socket | null;
  connected: boolean;
}

const SocketContext = createContext<SocketContextValue>({ socket: null, connected: false });

export const useSocket = () => useContext(SocketContext);

interface SocketProviderProps {
  children: ReactNode;
}

export const SocketProvider = ({ children }: SocketProviderProps) => {
  const [connected, setConnected] = useState(false);
  const [socket, setSocket] = useState<Socket | null>(null);

  useMountEffect(() => {
    // Always connect via current origin so dev proxy and session cookies stay aligned.
    const wsUrl = window.location.origin;
    const socketPath = withBasePath('/socket.io');

    console.log('SocketProvider: Connecting to', wsUrl);

    const nextSocket = io(wsUrl, {
      path: socketPath,
      transports: ['polling', 'websocket'],
      withCredentials: true,
    });

    setSocket(nextSocket);

    attachSocketLifecycle(nextSocket, {
      onConnect: (transportName) => {
        console.log('✅ Socket connected via', transportName);
        setConnected(true);
      },
      onDisconnect: (reason) => {
        console.log('Socket disconnected:', reason);
        setConnected(false);
      },
      onConnectError: (err, stoppedReconnecting) => {
        console.error('Socket connection error:', err.message);
        setConnected(false);
        if (stoppedReconnecting) {
          console.warn(
            'SocketProvider: Stopping reconnection after repeated HTTP 400 polling errors (falling back to HTTP polling)',
          );
        }
      },
    });

    return () => {
      console.log('SocketProvider: Disconnecting');
      nextSocket.disconnect();
    };
  });

  const contextValue = useMemo(() => ({ socket, connected }), [socket, connected]);

  return <SocketContext.Provider value={contextValue}>{children}</SocketContext.Provider>;
};
