import { describe, expect, it, vi } from 'vitest';

import { readStreamChunks, sseEventData } from './stream';

function streamOf(...parts: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const part of parts) controller.enqueue(encoder.encode(part));
      controller.close();
    },
  });
}

describe('readStreamChunks', () => {
  it('joins a piece that arrives in two reads and hands over the rest at the end', async () => {
    const chunks: string[] = [];
    await readStreamChunks(streamOf('one\ntw', 'o\nthree'), '\n', (c) => chunks.push(c));
    expect(chunks).toEqual(['one', 'two', 'three']);
  });

  it('splits on a blank line for server-sent events', async () => {
    const chunks: string[] = [];
    await readStreamChunks(streamOf('data: 1\n\ndata: 2\n\n'), '\n\n', (c) => chunks.push(c));
    expect(chunks).toEqual(['data: 1', 'data: 2']);
  });

  it('releases the lock when the stream ends', async () => {
    const body = streamOf('one\n');
    await readStreamChunks(body, '\n', () => {});
    expect(body.locked).toBe(false);
  });

  it('releases the lock when the read is aborted', async () => {
    const abort = new DOMException('Aborted', 'AbortError');
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        controller.error(abort);
      },
    });
    await expect(readStreamChunks(body, '\n', () => {})).rejects.toBe(abort);
    expect(body.locked).toBe(false);
  });

  it('cancels the stream when the callback throws', async () => {
    const cancel = vi.fn();
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('one\n'));
      },
      cancel,
    });
    const failure = new Error('no');
    await expect(
      readStreamChunks(body, '\n', () => {
        throw failure;
      }),
    ).rejects.toBe(failure);
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(body.locked).toBe(false);
  });
});

describe('sseEventData', () => {
  it('joins the data lines and leaves the other fields out', () => {
    expect(sseEventData('event: progress\nid: 4\ndata: {"a":\ndata: 1}')).toBe('{"a":\n1}');
  });

  it('gives null for a block with no data', () => {
    expect(sseEventData(': keep-alive')).toBeNull();
    expect(sseEventData('data:')).toBeNull();
  });
});
