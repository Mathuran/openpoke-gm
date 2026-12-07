export const runtime = 'nodejs';

// Tells the server the user is writing so it holds the next reply. No text is sent.
export async function POST() {
  const serverBase = process.env.PY_SERVER_URL || 'http://localhost:8001';
  try {
    await fetch(`${serverBase.replace(/\/$/, '')}/api/v1/chat/typing`, { method: 'POST' });
  } catch (e) {
    console.error('[typing-proxy] upstream error', e);
  }
  return new Response(null, { status: 204 });
}
