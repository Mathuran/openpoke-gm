// Streams the Python server's avatar events to the browser. The generic /api/py proxy reads a whole
// response before answering, which would hold a server-sent stream back forever, so this passes the
// body straight through. The browser's Last-Event-ID (or ?after=) is forwarded so a reconnect resumes.
export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';

export async function GET(req: Request) {
  let serverBase = 'http://localhost:8001';
  if (process.env.PY_SERVER_URL) serverBase = process.env.PY_SERVER_URL; // an empty value means "not set", as in the chat route
  serverBase = serverBase.replace(/\/$/, '');
  const after = new URL(req.url).searchParams.get('after');
  const lastEventId = req.headers.get('last-event-id');
  const url = `${serverBase}/api/v1/avatar/events${after ? `?after=${encodeURIComponent(after)}` : ''}`;

  try {
    const upstream = await fetch(url, {
      headers: { Accept: 'text/event-stream', ...(lastEventId ? { 'Last-Event-ID': lastEventId } : {}) },
      cache: 'no-store',
      signal: req.signal, // the browser went away: stop reading from the server too
    });
    if (!upstream.ok || !upstream.body) {
      return new Response('Avatar stream unavailable', { status: 502 });
    }
    return new Response(upstream.body, {
      headers: {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache, no-transform',
        'X-Accel-Buffering': 'no',
      },
    });
  } catch (error) {
    if (!(error instanceof Error && error.name === 'AbortError'))
      console.error('[avatar-proxy] failed to reach the server', error);
    return new Response('Avatar stream unavailable', { status: 502 });
  }
}
