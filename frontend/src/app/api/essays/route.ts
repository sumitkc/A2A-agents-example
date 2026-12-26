// Forwards the request to the Python API and passes its event stream straight through.
const API_URL = process.env.API_URL ?? "http://127.0.0.1:8000";

export async function POST(request: Request) {
  try {
    const upstream = await fetch(`${API_URL}/api/essays`, {
      method: "POST",
      // Passed on as received: the API rejects anything that is not JSON.
      headers: { "Content-Type": request.headers.get("content-type") ?? "" },
      body: await request.text(),
      signal: request.signal,
    });
    return new Response(upstream.body, {
      status: upstream.status,
      headers: {
        "Content-Type": upstream.headers.get("content-type") ?? "application/json",
        "Cache-Control": "no-cache, no-transform",
      },
    });
  } catch {
    return Response.json({ error: "The Python API is not running on port 8000." }, { status: 502 });
  }
}
