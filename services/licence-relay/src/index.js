/**
 * TanCat licence relay - the only piece of ours in the purchase path.
 *
 * The product never holds a merchant API key, so it cannot talk to the store
 * directly. It talks to this Worker instead; this Worker holds the key as a secret
 * and forwards three operations:
 *
 *   POST /activate    { key, instance_name }          -> { activation: {...} }
 *   POST /validate    { key, instance_id }            -> { status, expires_at }
 *   POST /deactivate  { key, instance_id }            -> { released: true }
 *
 * Failures answer with OUR error codes, never the store's status machine:
 *
 *   activation_limit   the key is on its maximum number of machines   (403)
 *   not_recognised     the key is not one of ours                     (404)
 *   already_released   this machine was already released               (409)
 *   revoked_or_expired the key is disabled or past its expiry         (410)
 *   not_found          the key/instance pair is unknown on validate    (404)
 *   upstream_error     anything else - the caller treats it as unreachable
 *
 * The product maps those codes to sentences. No provider name appears in any
 * response body: these strings can reach a buyer's screen.
 */

const UPSTREAM_STATUS = {
  403: 'activation_limit',
  404: 'not_recognised',
  409: 'already_released',
  410: 'revoked_or_expired',
};

/** Path allowed to reach the browser. The product is not a browser, so this is
 *  only for the docs site's "activate" helper; everything else gets no CORS. */
const DEFAULT_ALLOWED_ORIGIN = 'https://tancat.dev';

function corsHeaders(request, env) {
  const allowed = (env.ALLOWED_ORIGIN || DEFAULT_ALLOWED_ORIGIN).trim();
  const origin = request.headers.get('Origin') || '';
  if (!origin || origin !== allowed) return {};
  return {
    'Access-Control-Allow-Origin': allowed,
    'Access-Control-Allow-Methods': 'POST, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type',
    'Access-Control-Max-Age': '600',
    Vary: 'Origin',
  };
}

function json(body, status, extraHeaders = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...extraHeaders },
  });
}

/** The upstream call. The key never leaves this Worker's memory. */
async function upstream(env, path, payload) {
  const base = (env.API_BASE || '').replace(/\/$/, '');
  if (!base || !env.API_KEY) {
    return { status: 503, body: {} };
  }
  const response = await fetch(`${base}${path}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
      'x-api-key': env.API_KEY,
    },
    body: JSON.stringify(payload),
  });
  let body = {};
  try {
    body = await response.json();
  } catch {
    body = {};
  }
  return { status: response.status, body };
}

/** Our codes. The product maps these to sentences; none of them is the store's. */
const OUR_CODES = ['activation_limit', 'not_recognised', 'already_released', 'revoked_or_expired', 'not_found'];

/**
 * The store's message, lowercased, as one string. Its 400 bodies carry the useful
 * text in `message` (and sometimes repeat it in `error`).
 */
function messageOf(body) {
  const parts = [body?.message, body?.error, body?.detail]
    .filter((value) => typeof value === 'string')
    .map((value) => value.toLowerCase());
  return parts.join(' | ');
}

/**
 * Classify an upstream failure into one of OUR codes.
 *
 * **Both** the status and the message are read, because the live store does not use
 * the codes its reference page implies (observed 2026-11-26, test API):
 *
 *   - activation limit reached  -> 400 {"error":"Bad Request","message":"Activation limit reached"}
 *   - already deactivated       -> 400 {"message":"License key instnace is already deactivated"}
 *   - not found                 -> 404
 *   - revoked / expired         -> 410
 *
 * A status-only mapping told the buyer "could not reach the licence service" when
 * the truth was "this key is already in use" (t-1508). The message wins when it
 * names a cause the status does not.
 */
function codeFor(status, operation, body) {
  const explicit = String(body?.error || body?.code || '').trim();
  if (OUR_CODES.includes(explicit)) {
    return explicit;
  }

  const message = messageOf(body);
  // The store's own spelling of "instance" is misspelt in this message; match the
  // words either side of it so a correction on their side cannot unmatch us.
  if (message.includes('already deactivated') || message.includes('already released')) {
    return 'already_released';
  }
  if (message.includes('activation limit')) {
    return 'activation_limit';
  }
  if (message.includes('disabled') || message.includes('revoked') || message.includes('expired')) {
    return 'revoked_or_expired';
  }
  if (message.includes('not found') || message.includes('does not exist') || message.includes('unknown key')) {
    return operation === 'validate' ? 'not_found' : 'not_recognised';
  }
  if (message.includes('invalid') || message.includes('not recognised') || message.includes('not recognized')) {
    return operation === 'validate' ? 'not_found' : 'not_recognised';
  }

  if (status === 403) return 'activation_limit';
  if (status === 404) return operation === 'validate' ? 'not_found' : 'not_recognised';
  if (status === 409) return 'already_released';
  if (status === 410) return 'revoked_or_expired';
  return 'upstream_error';
}

/**
 * The store answers an activation with the licence object, sometimes wrapped in a
 * `license` key (the shape read from its API on 2026-11-26). Unwrap once, here, so a
 * wrapper cannot silently empty the created_at date the 12-month window runs from.
 */
function licenceObject(body) {
  const inner = body?.license ?? body?.licence ?? body;
  return inner && typeof inner === 'object' ? inner : {};
}

/** The shape the product caches. Field names are part of the contract. */
function activationFrom(body, key, instanceName) {
  const licence = licenceObject(body);
  const instance = licence?.instance || {};
  return {
    key: licence?.key || key,
    status: licence?.status || 'active',
    created_at: licence?.created_at || new Date().toISOString(),
    expires_at: licence?.expires_at || '',
    activation_limit: typeof licence?.activation_limit === 'number' ? licence.activation_limit : null,
    tier: licence?.tier || 'pro',
    instance: {
      id: instance.id || '',
      name: instance.name || instanceName,
      status: instance.status || 'active',
    },
  };
}

/* ---------------------------------------------------------------------------
 * The certificate (t-1745)
 *
 * The product stores a licence file, and a file can be edited. On a successful
 * activate - and on a successful validate - the Worker signs the facts that decide
 * what a licence is worth, with a private key held as the SIGNING_KEY_JWK secret.
 * Nothing that decays is signed: no last_checked, no short expiry. A decaying field
 * would force a fresh signature to stay valid, which is a phone-home by another name.
 *
 * ECDSA P-256 with SHA-256: Cloudflare's WebCrypto documents ECDSA; Ed25519 is not
 * documented for this runtime, so the product verifies P-256. The signature is the
 * raw r||s form WebCrypto returns; the product converts it before verifying.
 * ------------------------------------------------------------------------- */

/** The salt src/licensing/fingerprint.py hashes each identifier with, and the digest of the set. */
const FINGERPRINT_SALT = 'tancat-machine-identity-v1';

/** Only string values with something in them are components; anything else is dropped. */
function normaliseFingerprint(value) {
  if (!value || typeof value !== 'object') {
    return {};
  }
  const out = {};
  for (const [name, item] of Object.entries(value)) {
    if (typeof item === 'string' && item.trim()) {
      out[name] = item.trim();
    }
  }
  return out;
}

/**
 * The stable digest of a fingerprint set, and the instance name the store records.
 *
 * The same arithmetic as `fingerprint.digest()` in the product: the salt, then the components
 * sorted by name as `name=value` joined with `|`, SHA-256, first 32 hex characters. Both sides
 * must agree or an activation would record a machine the product cannot recognise.
 */
async function digestOf(fingerprint) {
  const names = Object.keys(fingerprint).sort();
  if (!names.length) {
    return '';
  }
  const joined = names.map((name) => `${name}=${fingerprint[name]}`).join('|');
  const bytes = new TextEncoder().encode(`${FINGERPRINT_SALT}:${joined}`);
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(hash))
    .map((byte) => byte.toString(16).padStart(2, '0'))
    .join('')
    .slice(0, 32);
}

/** JSON with sorted keys and no spaces, so the Worker and the product sign the same bytes. */
function stable(value) {
  if (Array.isArray(value)) {
    return `[${value.map(stable).join(',')}]`;
  }
  if (value && typeof value === 'object') {
    const parts = Object.keys(value)
      .sort()
      .map((name) => `${JSON.stringify(name)}:${stable(value[name])}`);
    return `{${parts.join(',')}}`;
  }
  return JSON.stringify(value === undefined ? null : value);
}

/** The last release date the purchased updates cover: the purchase date plus 12 months. */
function windowEnd(createdAt) {
  const start = new Date(createdAt);
  if (Number.isNaN(start.getTime())) {
    return '';
  }
  const end = new Date(start);
  end.setUTCMonth(end.getUTCMonth() + 12);
  return end.toISOString().slice(0, 10);
}

async function signingKey(env) {
  const raw = env?.SIGNING_KEY_JWK;
  if (!raw) {
    return null;
  }
  try {
    const jwk = typeof raw === 'string' ? JSON.parse(raw) : raw;
    return await crypto.subtle.importKey(
      'jwk',
      jwk,
      { name: 'ECDSA', namedCurve: 'P-256' },
      false,
      ['sign'],
    );
  } catch {
    return null;
  }
}

function base64(bytes) {
  let binary = '';
  const view = new Uint8Array(bytes);
  for (let i = 0; i < view.length; i += 1) {
    binary += String.fromCharCode(view[i]);
  }
  return btoa(binary);
}

async function certificate(env, { key, instanceId, fingerprint, tier, createdAt }) {
  const signing = await signingKey(env);
  const set = normaliseFingerprint(fingerprint);
  // t-1753: an empty set must never be signed. A certificate over {} would verify at issue and
  // fail the next load, which locks a paying buyer out after their first update.
  if (!signing || !instanceId || !Object.keys(set).length) {
    return null;
  }
  const fields = {
    key,
    instance_id: instanceId,
    fingerprint: set,
    tier: tier || 'pro',
    window_end: windowEnd(createdAt || new Date().toISOString()),
    release_date: new Date().toISOString().slice(0, 10),
  };
  const bytes = new TextEncoder().encode(stable(fields));
  const signature = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, signing, bytes);
  return { ...fields, signature: base64(signature) };
}

async function readBody(request) {
  try {
    const data = await request.json();
    return data && typeof data === 'object' ? data : {};
  } catch {
    return {};
  }
}

function requiredText(value) {
  return typeof value === 'string' ? value.trim() : '';
}

async function handle(request, env) {
  const url = new URL(request.url);
  const path = url.pathname.replace(/\/+$/, '') || '/';
  const operation = path.replace(/^\//, '');

  if (request.method === 'OPTIONS') {
    return new Response(null, { status: 204, headers: corsHeaders(request, env) });
  }
  if (request.method !== 'POST') {
    return json({ error: 'method_not_allowed' }, 405);
  }
  if (!['activate', 'validate', 'deactivate'].includes(operation)) {
    return json({ error: 'not_found' }, 404);
  }

  const body = await readBody(request);
  const key = requiredText(body.key);
  if (!key) {
    return json({ error: 'not_recognised' }, 400);
  }

  if (operation === 'activate') {
    const fingerprint = normaliseFingerprint(body.fingerprint);
    // The store's instance name is the digest of the set, so its list names a machine and its
    // activation limit counts machines rather than reinstalls (t-1745). A request with no set
    // (an old client) keeps the name it sent.
    const instanceName =
      (await digestOf(fingerprint)) || requiredText(body.instance_name) || 'this machine';
    const { status, body: upstreamBody } = await upstream(env, '/v1/licenses/activate', {
      key,
      instance_name: instanceName,
    });
    if (status === 200) {
      const activation = activationFrom(upstreamBody, key, instanceName);
      const signed = await certificate(env, {
        key: activation.key,
        instanceId: activation.instance.id,
        fingerprint,
        tier: body.tier,
        createdAt: activation.created_at,
      });
      return json({ activation: signed ? { ...activation, ...signed } : activation }, 200);
    }
    return json({ error: codeFor(status, 'activate', upstreamBody) }, status || 502);
  }

  const instanceId = requiredText(body.instance_id);
  if (!instanceId) {
    return json({ error: 'not_found' }, 400);
  }

  if (operation === 'validate') {
    const fingerprint = normaliseFingerprint(body.fingerprint);
    if (!Object.keys(fingerprint).length) {
      // Nothing to sign against: refuse rather than issue a certificate over an empty set.
      return json({ error: 'not_recognised' }, 400);
    }
    const { status, body: upstreamBody } = await upstream(env, '/v1/licenses/validate', {
      key,
      instance_id: instanceId,
    });
    if (status === 200) {
      const licence = licenceObject(upstreamBody);
      const recorded = licence?.instance?.name || '';
      if (recorded && recorded !== (await digestOf(fingerprint))) {
        // The set does not belong to this instance: sign nothing.
        return json({ error: 'not_recognised' }, 400);
      }
      const signed = await certificate(env, {
        key,
        instanceId,
        fingerprint,
        tier: body.tier,
        createdAt: licence?.created_at,
      });
      return json(
        {
          status: licence?.status || '',
          expires_at: licence?.expires_at || '',
          ...(signed || {}),
        },
        200,
      );
    }
    return json({ error: codeFor(status, 'validate', upstreamBody) }, status || 502);
  }

  const { status, body: upstreamBody } = await upstream(env, '/v1/licenses/deactivate', {
    key,
    instance_id: instanceId,
  });
  if (status === 200) {
    return json({ released: true }, 200);
  }
  return json({ error: codeFor(status, 'deactivate', upstreamBody) }, status || 502);
}

export default {
  async fetch(request, env) {
    const headers = corsHeaders(request, env);
    try {
      const response = await handle(request, env);
      for (const [name, value] of Object.entries(headers)) {
        response.headers.set(name, value);
      }
      return response;
    } catch {
      // Never leak an upstream error message: it can carry a provider's wording.
      return json({ error: 'upstream_error' }, 502, headers);
    }
  },
};

// Exported for services/licence-relay/test/sign.test.mjs; the Worker ignores them.
export {
  stable as __stable,
  windowEnd as __windowEnd,
  certificate as __certificate,
  digestOf as __digestOf,
  normaliseFingerprint as __normaliseFingerprint,
};
