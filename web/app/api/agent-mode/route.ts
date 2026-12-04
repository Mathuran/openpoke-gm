export const runtime = 'nodejs';

const upstreamUrl = () => {
  const serverBase = process.env.PY_SERVER_URL || 'http://localhost:8001';
  return `${serverBase.replace(/\/$/, '')}/api/v1/meta/agent-mode`;
};

async function relay(upstream: Response) {
  const text = await upstream.text();
  return new Response(text, {
    status: upstream.status,
    headers: { 'Content-Type': upstream.headers.get('Content-Type') || 'application/json' },
  });
}

// Which agent setup is live: { mode: 'new' | 'legacy', source, options }
export async function GET() {
  try {
    return await relay(await fetch(upstreamUrl(), { cache: 'no-store' }));
  } catch (e: any) {
    return new Response(e?.message || 'Server error', { status: 502 });
  }
}

// Switch it: body { mode: 'new' | 'legacy' }. Applies from the next message.
export async function POST(req: Request) {
  let body: any;
  try {
    body = await req.json();
  } catch (e) {
    return new Response('Invalid JSON', { status: 400 });
  }

  const { mode } = body || {};
  if (mode !== 'new' && mode !== 'legacy') {
    return new Response('Missing or invalid mode', { status: 400 });
  }

  try {
    return await relay(
      await fetch(upstreamUrl(), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode }),
      }),
    );
  } catch (e: any) {
    return new Response(e?.message || 'Server error', { status: 502 });
  }
}
