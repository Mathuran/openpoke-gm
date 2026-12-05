export const dynamic = 'force-dynamic';

const serverBase = process.env.PY_SERVER_URL || 'http://localhost:8001';
const settingsPath = `${serverBase.replace(/\/$/, '')}/api/v1/settings`;

async function forward(method: 'GET' | 'PUT', body?: string) {
  try {
    const res = await fetch(settingsPath, {
      method,
      headers: {
        Accept: 'application/json',
        ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
      body,
      cache: 'no-store',
    });

    const bodyText = await res.text();
    const headers = new Headers({ 'Content-Type': 'application/json; charset=utf-8' });
    return new Response(bodyText || '{}', { status: res.status, headers });
  } catch (error: any) {
    const message = error?.message || 'Failed to reach Python server';
    return new Response(JSON.stringify({ ok: false, error: message }), {
      status: 502,
      headers: { 'Content-Type': 'application/json; charset=utf-8' },
    });
  }
}

export async function GET() {
  return forward('GET');
}

export async function PUT(request: Request) {
  const body = await request.text();
  return forward('PUT', body || '{}');
}
