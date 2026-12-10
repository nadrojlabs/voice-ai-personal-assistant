/**
 * Cloudflare Worker + D1 Cron Scheduler for Voice AI Personal Assistant.
 *
 * - POST   /api/calls             -> Queue a future outbound call in D1
 * - GET    /api/calls             -> List pending outbound calls
 * - DELETE /api/calls/:id         -> Cancel a pending outbound call
 * - POST   /api/trigger-outbound  -> Dispatch an outbound call to LiveKit immediately
 * - scheduled() (every 1 minute)  -> Dispatch all due pending calls to LiveKit Cloud
 */

export interface Env {
  DB: D1Database;
  LIVEKIT_URL: string;
  LIVEKIT_API_KEY: string;
  LIVEKIT_API_SECRET: string;
  DISPATCH_WEBHOOK_SECRET: string;
  LIVEKIT_AGENT_NAME?: string;
}

interface OutboundCallPayload {
  mode?: string;
  task_id?: string;
  target_name: string;
  target_phone_e164: string;
  call_at_iso: string;
  objective: string;
  constraints?: string;
  fallback_instructions?: string;
  user_details?: {
    name?: string;
    callback_phone?: string;
    email?: string;
    vehicle?: string;
  };
}

interface ScheduledCallRow {
  id: string;
  target_name: string;
  target_phone_e164: string;
  call_at_iso: string;
  call_at_epoch_ms: number;
  objective: string;
  payload_json: string;
  status: string;
  dispatch_id: string | null;
  last_error: string | null;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function base64UrlEncode(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i++) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function base64UrlEncodeJson(obj: unknown): string {
  return base64UrlEncode(new TextEncoder().encode(JSON.stringify(obj)));
}

async function createLiveKitDispatchJwt(
  apiKey: string,
  apiSecret: string,
  roomName: string
): Promise<string> {
  const nowSec = Math.floor(Date.now() / 1000);
  const header = { alg: "HS256", typ: "JWT" };
  const payload = {
    iss: apiKey,
    nbf: nowSec - 10,
    exp: nowSec + 300,
    video: {
      roomAdmin: true,
      room: roomName,
    },
  };

  const signingInput = `${base64UrlEncodeJson(header)}.${base64UrlEncodeJson(payload)}`;
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(apiSecret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const signature = await crypto.subtle.sign(
    "HMAC",
    key,
    new TextEncoder().encode(signingInput)
  );
  return `${signingInput}.${base64UrlEncode(new Uint8Array(signature))}`;
}

async function dispatchToLiveKit(
  env: Env,
  roomName: string,
  payloadJson: string
): Promise<{ id: string }> {
  const httpBase = env.LIVEKIT_URL.replace(/^wss:\/\//i, "https://")
    .replace(/^ws:\/\//i, "http://")
    .replace(/\/+$/, "");
  const agentName = (env.LIVEKIT_AGENT_NAME || "voice-ai-personal-assistant").trim();
  const token = await createLiveKitDispatchJwt(
    env.LIVEKIT_API_KEY,
    env.LIVEKIT_API_SECRET,
    roomName
  );

  const resp = await fetch(
    `${httpBase}/twirp/livekit.AgentDispatchService/CreateDispatch`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({
        agent_name: agentName,
        room: roomName,
        metadata: payloadJson,
      }),
    }
  );

  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(`LiveKit CreateDispatch failed (${resp.status}): ${errText}`);
  }
  const data = (await resp.json()) as { id?: string };
  return { id: data.id || roomName };
}

function isAuthorized(request: Request, env: Env): boolean {
  const expected = env.DISPATCH_WEBHOOK_SECRET;
  if (!expected) return false;
  const authHeader = request.headers.get("Authorization") || "";
  return authHeader === `Bearer ${expected}`;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/health") {
      return jsonResponse({ ok: true, service: "voice-ai-outbound-scheduler" });
    }

    if (!isAuthorized(request, env)) {
      return jsonResponse({ error: "Unauthorized" }, 401);
    }

    // POST /api/calls — Schedule a future outbound call
    if (request.method === "POST" && url.pathname === "/api/calls") {
      let body: OutboundCallPayload;
      try {
        body = (await request.json()) as OutboundCallPayload;
      } catch {
        return jsonResponse({ error: "Invalid JSON body" }, 400);
      }

      if (!body.target_name || !body.target_phone_e164 || !body.call_at_iso || !body.objective) {
        return jsonResponse(
          { error: "Missing required fields: target_name, target_phone_e164, call_at_iso, objective" },
          400
        );
      }

      const callAtMs = Date.parse(body.call_at_iso);
      if (Number.isNaN(callAtMs)) {
        return jsonResponse({ error: `Invalid call_at_iso: ${body.call_at_iso}` }, 400);
      }

      const id = body.task_id?.trim() || `call_${crypto.randomUUID().slice(0, 10)}`;
      const normalizedPayload: OutboundCallPayload = {
        ...body,
        mode: "outbound",
        task_id: id,
      };
      const nowIso = new Date().toISOString();

      await env.DB.prepare(
        `INSERT INTO scheduled_calls
          (id, target_name, target_phone_e164, call_at_iso, call_at_epoch_ms, objective, payload_json, status, created_at, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)`
      )
        .bind(
          id,
          body.target_name.trim(),
          body.target_phone_e164.trim(),
          body.call_at_iso.trim(),
          callAtMs,
          body.objective.trim(),
          JSON.stringify(normalizedPayload),
          nowIso,
          nowIso
        )
        .run();

      console.log(
        JSON.stringify({
          event: "outbound_call_scheduled",
          id,
          target_name: body.target_name,
          call_at_iso: body.call_at_iso,
        })
      );
      return jsonResponse({ id, status: "pending", call_at_iso: body.call_at_iso }, 201);
    }

    // GET /api/calls — List pending scheduled calls
    if (request.method === "GET" && url.pathname === "/api/calls") {
      const { results } = await env.DB.prepare(
        `SELECT id, target_name, target_phone_e164, call_at_iso, objective, status, dispatch_id
         FROM scheduled_calls
         WHERE status = 'pending'
         ORDER BY call_at_epoch_ms ASC
         LIMIT 20`
      ).all();
      return jsonResponse({ calls: results || [] });
    }

    // DELETE /api/calls/:id — Cancel a pending call
    const deleteMatch = url.pathname.match(/^\/api\/calls\/([A-Za-z0-9_-]+)$/);
    if (request.method === "DELETE" && deleteMatch) {
      const id = deleteMatch[1];
      const nowIso = new Date().toISOString();
      const result = await env.DB.prepare(
        `UPDATE scheduled_calls
         SET status = 'canceled', updated_at = ?
         WHERE id = ? AND status = 'pending'`
      )
        .bind(nowIso, id)
        .run();

      if (!result.meta.changes) {
        return jsonResponse({ error: "Pending call not found" }, 404);
      }
      console.log(JSON.stringify({ event: "outbound_call_canceled", id }));
      return jsonResponse({ id, status: "canceled" });
    }

    // POST /api/trigger-outbound — Immediately dispatch an outbound call
    if (request.method === "POST" && url.pathname === "/api/trigger-outbound") {
      let body: OutboundCallPayload;
      try {
        body = (await request.json()) as OutboundCallPayload;
      } catch {
        return jsonResponse({ error: "Invalid JSON body" }, 400);
      }

      const id = body.task_id?.trim() || `call_${crypto.randomUUID().slice(0, 10)}`;
      const roomName = `outbound-${id}`;
      const payloadJson = JSON.stringify({ ...body, mode: "outbound", task_id: id });
      try {
        const dispatch = await dispatchToLiveKit(env, roomName, payloadJson);
        console.log(
          JSON.stringify({
            event: "outbound_call_dispatched_immediate",
            id,
            dispatch_id: dispatch.id,
          })
        );
        return jsonResponse({ id, room: roomName, dispatch_id: dispatch.id });
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        console.error(JSON.stringify({ event: "outbound_dispatch_error", id, error: message }));
        return jsonResponse({ error: message }, 502);
      }
    }

    return jsonResponse({ error: "Not found" }, 404);
  },

  async scheduled(_controller: ScheduledController, env: Env): Promise<void> {
    const nowMs = Date.now();
    const { results } = await env.DB.prepare(
      `SELECT id, target_name, target_phone_e164, call_at_iso, call_at_epoch_ms, objective, payload_json, status
       FROM scheduled_calls
       WHERE status = 'pending' AND call_at_epoch_ms <= ?
       ORDER BY call_at_epoch_ms ASC
       LIMIT 10`
    )
      .bind(nowMs)
      .all<ScheduledCallRow>();

    if (!results || results.length === 0) {
      return;
    }

    for (const row of results) {
      const nowIso = new Date().toISOString();
      // Claim the row atomically so overlapping cron ticks cannot double-dial
      const claim = await env.DB.prepare(
        `UPDATE scheduled_calls
         SET status = 'dispatching', updated_at = ?
         WHERE id = ? AND status = 'pending'`
      )
        .bind(nowIso, row.id)
        .run();

      if (!claim.meta.changes) {
        continue;
      }

      const roomName = `outbound-${row.id}`;
      try {
        const dispatch = await dispatchToLiveKit(env, roomName, row.payload_json);
        await env.DB.prepare(
          `UPDATE scheduled_calls
           SET status = 'dispatched', dispatch_id = ?, updated_at = ?
           WHERE id = ?`
        )
          .bind(dispatch.id, new Date().toISOString(), row.id)
          .run();

        console.log(
          JSON.stringify({
            event: "outbound_call_dispatched",
            id: row.id,
            target_name: row.target_name,
            dispatch_id: dispatch.id,
          })
        );
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        await env.DB.prepare(
          `UPDATE scheduled_calls
           SET status = 'failed', last_error = ?, updated_at = ?
           WHERE id = ?`
        )
          .bind(message.slice(0, 500), new Date().toISOString(), row.id)
          .run();

        console.error(
          JSON.stringify({
            event: "outbound_call_dispatch_failed",
            id: row.id,
            error: message,
          })
        );
      }
    }
  },
};
