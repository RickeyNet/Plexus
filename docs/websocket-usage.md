# WebSocket Usage

Connect to `/ws/jobs/{job_id}` after launching a job:

```javascript
const ws = new WebSocket("ws://localhost:8080/ws/jobs/1");
ws.onmessage = (event) => {
  const data = JSON.parse(event.data);
  if (data.type === "job_complete") {
    // The status the job ended in: success, partial, failed, cancelled or denied.
    console.log(`Job finished: ${data.status}`);
  } else if (data.type === "job_status") {
    // Where the job stands now: pending_approval, queued or running.
    console.log(`Job is ${data.status}`);
  } else if (data.type === undefined) {
    console.log(`[${data.level}] ${data.host ? data.host + ": " : ""}${data.message}`);
  }
};
```

## Frames

Every frame is one JSON object. A frame without `type` is a log line.

| Frame | When | Fields |
|---|---|---|
| Log line (no `type`) | The log so far, on connect (the last 2,000 lines; the whole log is `GET /api/jobs/{id}/events`), then each new line as it is written. | `level`, `message`, `host`, `timestamp` |
| `job_status` | After the log so far, with the job's status at that moment, and again when the job starts to run. | `job_id`, `status` (`pending_approval`, `queued` or `running`) |
| `job_complete` | The job ended; the server then closes the stream. A job that had already ended gets its log and this frame at once. | `job_id`, `status` (`success`, `partial`, `failed`, `cancelled` or `denied`) |
| `ping` | Every 120 seconds while the stream is idle. | none |

Ignore a `type` you do not know: more may be added.

A viewer who connects while the job runs gets every line once, in order:
the lines written before the connection, then the ones after it. A job that
fails before it starts (no credential, no hosts, a missing secret) sends its
error line and `job_complete` like any other.
