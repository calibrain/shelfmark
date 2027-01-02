import type { RequestListener } from 'node:http';
import { createServer } from 'node:http';

import { io } from 'socket.io-client';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { attachSocketLifecycle } from '../contexts/SocketContext.helpers';

const startServer = async (
  handler: RequestListener,
): Promise<{ url: string; close: () => Promise<void> }> => {
  const server = createServer(handler);
  await new Promise<void>((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve());
  });
  const address = server.address();
  if (!address || typeof address === 'string') {
    throw new Error('Expected bound TCP server address');
  }
  return {
    url: `http://127.0.0.1:${address.port}`,
    close: () =>
      new Promise<void>((resolve, reject) => {
        server.close((err) => (err ? reject(err) : resolve()));
      }),
  };
};

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

const HANDSHAKE_PACKET =
  '0{"sid":"test-sid","upgrades":[],"pingInterval":25000,"pingTimeout":20000,"maxPayload":1000000}';

describe('SocketContext polling HTTP 400 handling (#1964)', () => {
  const cleanups: Array<() => Promise<void> | void> = [];

  afterEach(async () => {
    const pending = cleanups.splice(0).toReversed();
    await Promise.all(pending.map((fn) => Promise.resolve(fn())));
  });

  it('stops sending /socket.io polling requests after 3 consecutive HTTP 400 responses', async () => {
    let handshakeCount = 0;
    let totalRequests = 0;

    const { url, close } = await startServer((req, res) => {
      totalRequests += 1;
      const parsed = new URL(req.url ?? '/', 'http://127.0.0.1');
      const sid = parsed.searchParams.get('sid');

      if (req.method === 'GET' && !sid) {
        handshakeCount += 1;
        res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
        res.end(HANDSHAKE_PACKET);
        return;
      }

      if (req.method === 'GET' && sid) {
        // Hold the initial long-poll open until the client aborts it on disconnect.
        const timer = setTimeout(() => {
          if (!res.writableEnded) {
            res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
            res.end('2');
          }
        }, 500);
        req.on('close', () => clearTimeout(timer));
        return;
      }

      if (req.method === 'POST') {
        res.writeHead(400, { 'Content-Type': 'text/plain; charset=UTF-8' });
        res.end('Invalid session None');
        return;
      }

      res.writeHead(404);
      res.end();
    });
    cleanups.push(close);

    const onConnect = vi.fn();
    const onDisconnect = vi.fn();
    const onConnectError = vi.fn();

    const socket = io(url, {
      path: '/socket.io',
      transports: ['polling'],
      reconnectionDelay: 30,
      reconnectionDelayMax: 30,
      randomizationFactor: 0,
    });
    cleanups.push(() => {
      socket.disconnect();
    });

    await new Promise<void>((resolve, reject) => {
      const timeout = setTimeout(
        () => reject(new Error('Timed out waiting for reconnection to stop')),
        2000,
      );
      attachSocketLifecycle(socket, {
        onConnect,
        onDisconnect,
        onConnectError: (err, stoppedReconnecting) => {
          onConnectError(err, stoppedReconnecting);
          if (stoppedReconnecting) {
            clearTimeout(timeout);
            resolve();
          }
        },
      });
    });

    // Allow Engine.IO's synchronous close cleanup to settle, then verify no further requests occur.
    await wait(50);
    const requestsAfterStop = totalRequests;
    await wait(250);

    expect(handshakeCount).toBe(3);
    expect(totalRequests).toBe(requestsAfterStop);
    expect(socket.active).toBe(false);
    expect(onConnectError).toHaveBeenCalledTimes(3);
    expect(onConnectError).toHaveBeenNthCalledWith(1, expect.any(Error), false);
    expect(onConnectError).toHaveBeenNthCalledWith(2, expect.any(Error), false);
    expect(onConnectError).toHaveBeenNthCalledWith(3, expect.any(Error), true);
  });

  it('recovers automatically from a one-off HTTP 400 while connecting', async () => {
    let postCount = 0;

    const { url, close } = await startServer((req, res) => {
      const parsed = new URL(req.url ?? '/', 'http://127.0.0.1');
      const sid = parsed.searchParams.get('sid');

      if (req.method === 'GET' && !sid) {
        res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
        res.end(HANDSHAKE_PACKET);
        return;
      }

      if (req.method === 'POST') {
        postCount += 1;
        if (postCount === 1) {
          res.writeHead(400, { 'Content-Type': 'text/plain; charset=UTF-8' });
          res.end('Invalid session None');
          return;
        }
        res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
        res.end('ok');
        return;
      }

      if (req.method === 'GET' && sid === 'test-sid') {
        if (postCount >= 2) {
          res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
          res.end('40{"sid":"nsp-1"}');
          return;
        }
        const timer = setTimeout(() => {
          if (!res.writableEnded) {
            res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
            res.end('2');
          }
        }, 500);
        req.on('close', () => clearTimeout(timer));
        return;
      }

      res.writeHead(404);
      res.end();
    });
    cleanups.push(close);

    const onDisconnect = vi.fn();
    const onConnectError = vi.fn();

    const socket = io(url, {
      path: '/socket.io',
      transports: ['polling'],
      reconnectionDelay: 30,
      reconnectionDelayMax: 30,
      randomizationFactor: 0,
    });
    cleanups.push(() => {
      socket.disconnect();
    });

    await new Promise<void>((resolve, reject) => {
      const timeout = setTimeout(
        () => reject(new Error('Timed out waiting for one-off 400 recovery')),
        2000,
      );
      attachSocketLifecycle(socket, {
        onConnect: () => {
          clearTimeout(timeout);
          resolve();
        },
        onDisconnect,
        onConnectError,
      });
    });

    expect(postCount).toBeGreaterThanOrEqual(2);
    expect(onConnectError).toHaveBeenCalledTimes(1);
    expect(onConnectError).toHaveBeenCalledWith(expect.any(Error), false);
    expect(socket.connected).toBe(true);
  });

  it('still reconnects normally after a server restart invalidates an active polling session', async () => {
    let session = 0;
    let activeSid = '';
    let sentRestart400 = false;
    let connectedCount = 0;

    const { url, close } = await startServer((req, res) => {
      const parsed = new URL(req.url ?? '/', 'http://127.0.0.1');
      const sid = parsed.searchParams.get('sid');

      if (req.method === 'GET' && !sid) {
        session += 1;
        activeSid = `sid-${session}`;
        res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
        res.end(
          `0{"sid":"${activeSid}","upgrades":[],"pingInterval":25000,"pingTimeout":20000,"maxPayload":1000000}`,
        );
        return;
      }

      if (req.method === 'POST' && sid === activeSid) {
        res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
        res.end('ok');
        return;
      }

      if (req.method === 'GET' && sid === activeSid) {
        if (session === 1 && !sentRestart400) {
          // Complete namespace handshake first, then simulate server restart on next poll.
          if (connectedCount === 0) {
            res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
            res.end(`40{"sid":"nsp-${session}"}`);
            return;
          }
          sentRestart400 = true;
          res.writeHead(400, { 'Content-Type': 'text/plain; charset=UTF-8' });
          res.end('Invalid session');
          return;
        }

        if (session === 2 && connectedCount === 1) {
          res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
          res.end(`40{"sid":"nsp-${session}"}`);
          return;
        }

        // Hold open poll until closed.
        const timer = setTimeout(() => {
          if (!res.writableEnded) {
            res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
            res.end('2');
          }
        }, 500);
        req.on('close', () => clearTimeout(timer));
        return;
      }

      res.writeHead(400);
      res.end('Invalid session');
    });
    cleanups.push(close);

    const onDisconnect = vi.fn();
    const onConnectError = vi.fn();

    const socket = io(url, {
      path: '/socket.io',
      transports: ['polling'],
      reconnectionDelay: 30,
      reconnectionDelayMax: 30,
      randomizationFactor: 0,
    });
    cleanups.push(() => {
      socket.disconnect();
    });

    await new Promise<void>((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error('Timed out waiting for reconnect')), 2000);
      attachSocketLifecycle(socket, {
        onConnect: () => {
          connectedCount += 1;
          if (connectedCount === 2) {
            clearTimeout(timeout);
            resolve();
          }
        },
        onDisconnect,
        onConnectError,
      });
    });

    expect(sentRestart400).toBe(true);
    expect(connectedCount).toBe(2);
    expect(socket.connected).toBe(true);
  });

  it('still reconnects after a transient HTTP 503 error during initial connection', async () => {
    let attempts = 0;

    const { url, close } = await startServer((req, res) => {
      const parsed = new URL(req.url ?? '/', 'http://127.0.0.1');
      const sid = parsed.searchParams.get('sid');

      if (req.method === 'GET' && !sid) {
        attempts += 1;
        if (attempts === 1) {
          res.writeHead(503, { 'Content-Type': 'text/plain; charset=UTF-8' });
          res.end('Service Unavailable');
          return;
        }
        res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
        res.end(HANDSHAKE_PACKET);
        return;
      }

      if (req.method === 'POST') {
        res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
        res.end('ok');
        return;
      }

      if (req.method === 'GET' && sid === 'test-sid') {
        res.writeHead(200, { 'Content-Type': 'text/plain; charset=UTF-8' });
        res.end('40{"sid":"nsp-1"}');
        return;
      }

      res.writeHead(404);
      res.end();
    });
    cleanups.push(close);

    const onDisconnect = vi.fn();
    const onConnectError = vi.fn();

    const socket = io(url, {
      path: '/socket.io',
      transports: ['polling'],
      reconnectionDelay: 30,
      reconnectionDelayMax: 30,
      randomizationFactor: 0,
    });
    cleanups.push(() => {
      socket.disconnect();
    });

    await new Promise<void>((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error('Timed out waiting for 503 retry')), 2000);
      attachSocketLifecycle(socket, {
        onConnect: () => {
          clearTimeout(timeout);
          resolve();
        },
        onDisconnect,
        onConnectError,
      });
    });

    expect(attempts).toBe(2);
    expect(onConnectError).toHaveBeenCalledTimes(1);
    expect(socket.connected).toBe(true);
  });

  it('only disconnects on HTTP 400 TransportErrors and ignores other connect errors', () => {
    const cases: Array<{ error: Error; shouldStop: boolean }> = [
      {
        error: Object.assign(new Error('xhr post error'), {
          type: 'TransportError',
          description: 400,
        }),
        shouldStop: true,
      },
      {
        error: Object.assign(new Error('xhr poll error'), {
          type: 'TransportError',
          context: { status: 400 },
        }),
        shouldStop: true,
      },
      {
        error: Object.assign(new Error('xhr poll error'), {
          type: 'TransportError',
          description: 502,
        }),
        shouldStop: false,
      },
      {
        error: Object.assign(new Error('xhr poll error'), {
          type: 'TransportError',
          description: 0,
        }),
        shouldStop: false,
      },
      {
        error: new Error('timeout'),
        shouldStop: false,
      },
    ];

    for (const { error, shouldStop } of cases) {
      const socket = io('http://127.0.0.1:1', { autoConnect: false });
      const disconnectSpy = vi.spyOn(socket, 'disconnect');
      const onConnectError = vi.fn();
      let connectErrorHandler: ((err: Error) => void) | undefined;
      const originalOn = socket.on.bind(socket);
      vi.spyOn(socket, 'on').mockImplementation((event, listener) => {
        if (event === 'connect_error') {
          connectErrorHandler = listener;
        }
        return originalOn(event, listener);
      });

      attachSocketLifecycle(socket, {
        onConnect: vi.fn(),
        onDisconnect: vi.fn(),
        onConnectError,
      });

      connectErrorHandler?.(error);
      connectErrorHandler?.(error);
      connectErrorHandler?.(error);

      expect(onConnectError).toHaveBeenNthCalledWith(1, error, false);
      expect(onConnectError).toHaveBeenNthCalledWith(2, error, false);
      expect(onConnectError).toHaveBeenNthCalledWith(3, error, shouldStop);
      expect(disconnectSpy).toHaveBeenCalledTimes(shouldStop ? 1 : 0);
    }
  });

  it('resets the consecutive HTTP 400 counter after connect or a non-400 error', () => {
    const socket = io('http://127.0.0.1:1', { autoConnect: false });
    const disconnectSpy = vi.spyOn(socket, 'disconnect');
    const onConnectError = vi.fn();
    let connectHandler: (() => void) | undefined;
    let connectErrorHandler: ((err: Error) => void) | undefined;
    const originalOn = socket.on.bind(socket);
    vi.spyOn(socket, 'on').mockImplementation((event, listener) => {
      if (event === 'connect') {
        connectHandler = listener;
      } else if (event === 'connect_error') {
        connectErrorHandler = listener;
      }
      return originalOn(event, listener);
    });

    attachSocketLifecycle(socket, {
      onConnect: vi.fn(),
      onDisconnect: vi.fn(),
      onConnectError,
    });

    const badRequest = Object.assign(new Error('xhr post error'), {
      type: 'TransportError',
      description: 400,
    });
    const transient503 = Object.assign(new Error('xhr poll error'), {
      type: 'TransportError',
      description: 503,
    });

    // Two 400s followed by a non-400 resets the counter.
    connectErrorHandler?.(badRequest);
    connectErrorHandler?.(badRequest);
    connectErrorHandler?.(transient503);
    connectErrorHandler?.(badRequest);
    connectErrorHandler?.(badRequest);
    expect(disconnectSpy).not.toHaveBeenCalled();

    // A successful connect also resets the counter.
    Object.defineProperty(socket.io, 'engine', {
      value: { transport: { name: 'polling' }, close: vi.fn() },
      configurable: true,
    });
    connectHandler?.();
    connectErrorHandler?.(badRequest);
    connectErrorHandler?.(badRequest);
    expect(disconnectSpy).not.toHaveBeenCalled();

    // A third consecutive 400 stops reconnection.
    connectErrorHandler?.(badRequest);
    expect(disconnectSpy).toHaveBeenCalledTimes(1);
    expect(onConnectError).toHaveBeenLastCalledWith(badRequest, true);
  });
});
