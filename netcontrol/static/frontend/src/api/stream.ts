/**
 * Reading a streamed response (server-sent events, NDJSON) piece by piece.
 * The streaming endpoints are called with `fetch` directly, since
 * `apiRequest` reads a whole body.
 */

/**
 * Read `body` as text and hand `onChunk` each piece that ends with
 * `separator` (a line break for NDJSON, a blank line for server-sent
 * events), then what is left when the stream ends. However the read ends,
 * an abort included, the reader's lock is released; when `onChunk` throws,
 * the stream is cancelled too, so the connection does not stay open.
 */
export async function readStreamChunks(
  body: ReadableStream<Uint8Array>,
  separator: string,
  onChunk: (chunk: string) => void,
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx = buffer.indexOf(separator);
      while (idx !== -1) {
        const chunk = buffer.slice(0, idx);
        buffer = buffer.slice(idx + separator.length);
        onChunk(chunk);
        idx = buffer.indexOf(separator);
      }
    }
    if (buffer.trim()) onChunk(buffer);
  } catch (err) {
    void reader.cancel().catch(() => {});
    throw err;
  } finally {
    try {
      reader.releaseLock();
    } catch {
      /* released already */
    }
  }
}

/**
 * The payload of one server-sent event block: its `data:` lines joined with
 * line breaks, as the specification says. The `id:`, `event:` and `retry:`
 * lines are left out. `null` for a block with no data (a comment, a
 * heartbeat).
 */
export function sseEventData(block: string): string | null {
  const dataLines: string[] = [];
  for (const line of block.split('\n')) {
    if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''));
  }
  const payload = dataLines.join('\n').trim();
  return payload || null;
}
