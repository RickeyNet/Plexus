import { useEffect, useRef } from 'react';

/** The `ws:` or `wss:` URL of `/ws/<path>` on the page's own host, matching the page's scheme. */
export function jobSocketUrl(path: string, location: Pick<Location, 'protocol' | 'host'> = window.location): string {
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${location.host}/ws/${path}`;
}

/** One socket frame as a JSON object, or undefined when it is not one (the frame is dropped). */
export function parseSocketMessage(data: unknown): Record<string, unknown> | undefined {
  if (typeof data !== 'string') return undefined;
  let parsed: unknown;
  try {
    parsed = JSON.parse(data);
  } catch {
    return undefined;
  }
  return parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)
    ? (parsed as Record<string, unknown>)
    : undefined;
}

export interface JobSocketHandlers {
  onOpen?: () => void;
  /** One JSON object message. `close` ends the stream from this side (onClose follows). */
  onMessage: (msg: Record<string, unknown>, close: () => void) => void;
  onError?: () => void;
  /** The socket closed: by the server, the network or `close`. */
  onClose?: () => void;
  /**
   * The hook is about to close the socket because `path` changed or the
   * component unmounted. Runs before the handlers are detached, so nothing
   * of this socket reaches the handlers afterwards.
   */
  onTeardown?: () => void;
}

/**
 * A WebSocket to `/ws/<path>` for as long as `path` is set: opened when it
 * is set, closed and opened again when it changes, closed when it is null or
 * the component unmounts. There is no automatic reconnect: a dropped socket
 * stays closed until `path` changes. The handlers are read through a ref, so
 * a new handler object each render does not reopen the socket.
 */
export function useJobSocket(path: string | null, handlers: JobSocketHandlers): void {
  const handlersRef = useRef(handlers);
  useEffect(() => {
    handlersRef.current = handlers;
  });

  useEffect(() => {
    if (!path) return;
    const ws = new WebSocket(jobSocketUrl(path));
    const close = () => ws.close();

    ws.onopen = () => handlersRef.current.onOpen?.();
    ws.onmessage = (event) => {
      const msg = parseSocketMessage(event.data);
      if (msg === undefined) return;
      handlersRef.current.onMessage(msg, close);
    };
    ws.onerror = () => handlersRef.current.onError?.();
    ws.onclose = () => handlersRef.current.onClose?.();

    return () => {
      handlersRef.current.onTeardown?.();
      // Detach handlers before close so buffered messages or the synthetic
      // onclose cannot bleed this stream's output into the next one.
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      try {
        ws.close();
      } catch {
        /* ignore */
      }
    };
  }, [path]);
}
