// Pass-through to the Python server for the QA panel: /api/py/<path> -> /api/v1/<path>.
// Only the QA panel's read/act endpoints are forwarded.
export const dynamic = 'force-dynamic';

const serverBase = (process.env.PY_SERVER_URL || 'http://localhost:8001').replace(/\/$/, '');
const ALLOWED = ['activity', 'mock-gmail', 'state'];

async function forward(request: Request, path: string[]) {
  const first = path[0];
  if (first === undefined || !ALLOWED.includes(first)) {
    return Response.json({ ok: false, error: 'not proxied' }, { status: 404 });
  }
  const search = new URL(request.url).search;
  const target = `${serverBase}/api/v1/${path.map(encodeURIComponent).join('/')}${search}`;
  const body = request.method === 'GET' ? undefined : await request.text();
  try {
    const res = await fetch(target, {
      method: request.method,
      headers: {
        Accept: 'application/json',
        ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
      body,
      cache: 'no-store',
    });
    const text = await res.text();
    return new Response(text || '{}', {
      status: res.status,
      headers: { 'Content-Type': res.headers.get('Content-Type') || 'application/json; charset=utf-8' },
    });
  } catch (error: any) {
    return Response.json({ ok: false, error: error?.message || 'Failed to reach Python server' }, { status: 502 });
  }
}

interface Ctx {
  params: { path: string[] };
}

export async function GET(request: Request, { params }: Ctx) {
  return forward(request, params.path);
}

export async function POST(request: Request, { params }: Ctx) {
  return forward(request, params.path);
}
