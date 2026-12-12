// Shared source: opl-release/scripts/asc/asc-client.mjs. Product checkouts vendor this file.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

export const DEFAULT_ASC_BASE_URL = 'https://api.appstoreconnect.apple.com';
export const EDITABLE_VERSION_STATES = new Set([
  'PREPARE_FOR_SUBMISSION',
  'DEVELOPER_REJECTED',
  'REJECTED',
  'METADATA_REJECTED',
  'WAITING_FOR_REVIEW',
  'INVALID_BINARY',
]);

function defaultSleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Create a short-lived ES256 JWT for the App Store Connect API.
 */
export function createAscJwt({ issuerId, keyId, privateKeyPem, nowSec = Math.floor(Date.now() / 1000), ttlSec = 900 }) {
  if (!issuerId || !keyId || !privateKeyPem) {
    throw new Error('createAscJwt requires issuerId, keyId, and privateKeyPem.');
  }
  const safeTtl = Math.min(Math.max(Number(ttlSec) || 900, 60), 1200);
  const header = Buffer.from(JSON.stringify({ alg: 'ES256', kid: keyId, typ: 'JWT' })).toString('base64url');
  const payload = Buffer.from(
    JSON.stringify({
      iss: issuerId,
      iat: nowSec,
      exp: nowSec + safeTtl,
      aud: 'appstoreconnect-v1',
    }),
  ).toString('base64url');
  const signingInput = `${header}.${payload}`;
  const signature = crypto.sign('sha256', Buffer.from(signingInput), {
    key: privateKeyPem,
    dsaEncoding: 'ieee-p1363',
  });
  return `${signingInput}.${signature.toString('base64url')}`;
}

export class AscApiError extends Error {
  constructor(message, { status, method, path: apiPath, errors = [] }) {
    super(message);
    this.name = 'AscApiError';
    this.status = status;
    this.method = method;
    this.apiPath = apiPath;
    this.errors = errors;
  }
}

function formatAscError(status, method, apiPath, rawBody) {
  let errors = [];
  let summary = '';
  try {
    const parsed = rawBody ? JSON.parse(rawBody) : null;
    if (Array.isArray(parsed?.errors)) {
      errors = parsed.errors;
      summary = errors
        .map((e) => [e.code, e.title, e.detail].filter(Boolean).join(': '))
        .filter(Boolean)
        .join(' | ');
    }
  } catch {
    summary = rawBody ? rawBody.slice(0, 300) : '';
  }
  const suffix = summary ? ` - ${summary}` : '';
  return new AscApiError(`App Store Connect API ${method} ${apiPath} failed (HTTP ${status})${suffix}`, {
    status,
    method,
    path: apiPath,
    errors,
  });
}

/**
 * Create a lightweight App Store Connect REST client backed by ES256 JWTs.
 */
export function createAscClient({
  issuerId,
  keyId,
  privateKeyPem,
  baseUrl = DEFAULT_ASC_BASE_URL,
  fetchImpl = globalThis.fetch,
  requestTimeoutMs = 30_000,
  sleepImpl = defaultSleep,
  nowMs = () => Date.now(),
}) {
  if (typeof fetchImpl !== 'function') {
    throw new Error('fetch implementation is required for createAscClient.');
  }
  const normalizedBase = baseUrl.replace(/\/+$/, '');
  let cachedToken = '';
  let tokenExpiresAtSec = 0;

  function getToken() {
    const nowSec = Math.floor(nowMs() / 1000);
    if (!cachedToken || nowSec >= tokenExpiresAtSec - 60) {
      const ttlSec = 900;
      cachedToken = createAscJwt({ issuerId, keyId, privateKeyPem, nowSec, ttlSec });
      tokenExpiresAtSec = nowSec + ttlSec;
    }
    return cachedToken;
  }


  async function request(method, apiPath, body, { deadline = Infinity } = {}) {
    const url = /^https?:\/\//i.test(apiPath)
      ? apiPath
      : normalizedBase + (apiPath.startsWith('/') ? '' : '/') + apiPath;
    if (new URL(url).origin !== new URL(normalizedBase).origin) {
      throw new Error('App Store Connect API pagination changed origin.');
    }
    const headers = { Authorization: 'Bearer ' + getToken(), Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const payload = JSON.stringify(body);
    const stopAt = Math.min(deadline, nowMs() + requestTimeoutMs);
    for (let attempt = 0; ; attempt++) {
      const signal = timeoutSignal(stopAt - nowMs());
      try {
        const response = await fetchImpl(url, { method, headers, body: payload, signal, redirect: 'error' });
        const text = await response.text();
        if (response.ok) return text ? JSON.parse(text) : null;
        if (method === 'GET' && attempt < 2 && (response.status === 429 || response.status >= 500)) {
          const retryAfter = Number(response.headers?.get('retry-after')) * 1000;
          const wait = Math.max(retryAfter || 0, 250 * 2 ** attempt * (1 + Math.random()));
          if (nowMs() + wait < stopAt) {
            await sleepImpl(wait);
            continue;
          }
        }
        throw formatAscError(response.status, method, apiPath, text);
      } catch (error) {
        if (method !== 'GET' && isUncertain(error)) {
          throw new Error(method + ' ' + apiPath + ' outcome unknown. Read back before retrying.', { cause: error });
        }
        throw error;
      }
    }
  }

  return {
    get: (apiPath, opts) => request('GET', apiPath, undefined, opts),
    post: (apiPath, body, opts) => request('POST', apiPath, body, opts),
    patch: (apiPath, body, opts) => request('PATCH', apiPath, body, opts),
    request,
  };
}

function timeoutSignal(ms) {
  if (!Number.isFinite(ms) || ms <= 0) throw new Error('App Store Connect deadline exceeded.');
  return AbortSignal.timeout(Math.ceil(ms));
}

function isUncertain(error) {
  if (error.cause && error.name === 'Error') return isUncertain(error.cause);
  return ['TimeoutError', 'AbortError', 'TypeError', 'SyntaxError'].includes(error.name) || error.status >= 500;
}

export async function fetchPaginated(client, initialPath) {
  const items = [];
  const included = [];
  let nextPath = initialPath;
  const seen = new Set();
  while (nextPath) {
    if (seen.has(nextPath)) throw new Error('App Store Connect pagination repeated a page.');
    seen.add(nextPath);
    const resp = await client.get(nextPath);
    if (Array.isArray(resp?.data)) items.push(...resp.data);
    if (Array.isArray(resp?.included)) included.push(...resp.included);
    nextPath = resp?.links?.next ?? '';
  }
  return { data: items, included };
}

export async function fetchAppRecord(client, bundleId) {
  const resp = await client.get(`/v1/apps?filter[bundleId]=${encodeURIComponent(bundleId)}&limit=5`);
  const app = (resp?.data ?? [])[0];
  if (!app) {
    throw new Error(`App not found in App Store Connect for bundleId "${bundleId}".`);
  }
  return app;
}

function selectEditableVersion(versions, targetVersion) {
  const list = Array.isArray(versions) ? versions : [];
  const iosVersions = list.filter((v) => !v?.attributes?.platform || v.attributes.platform === 'IOS');
  const editable = iosVersions.filter((v) => EDITABLE_VERSION_STATES.has(v?.attributes?.appStoreState));
  return (
    editable.find((v) => v?.attributes?.versionString === targetVersion) ??
    editable[0] ??
    iosVersions.find((v) => v?.attributes?.versionString === targetVersion) ??
    iosVersions[0] ??
    null
  );
}

export async function fetchEditableVersionParts(client, appId, targetVersion) {
  const resp = await fetchPaginated(
    client,
    `/v1/apps/${encodeURIComponent(appId)}/appStoreVersions?limit=20&include=appStoreVersionLocalizations,appStoreReviewDetail,build`,
  );
  const version = selectEditableVersion(resp?.data ?? [], targetVersion);
  if (!version) {
    throw new Error(`No editable iOS appStoreVersion found for app ${appId}.`);
  }
  const included = Array.isArray(resp?.included) ? resp.included : [];
  const locIds = new Set((version.relationships?.appStoreVersionLocalizations?.data ?? []).map((d) => d.id));
  const localizations = included.filter((i) => i.type === 'appStoreVersionLocalizations' && locIds.has(i.id));
  const reviewId = version.relationships?.appStoreReviewDetail?.data?.id ?? null;
  const reviewDetail = reviewId ? included.find((i) => i.type === 'appStoreReviewDetails' && i.id === reviewId) ?? null : null;
  const buildId = version.relationships?.build?.data?.id ?? null;
  const attachedBuild = buildId ? included.find((i) => i.type === 'builds' && i.id === buildId) ?? null : null;
  return { version, localizations, reviewDetail, attachedBuild };
}

export function decodeTerritoryCode(encodedId) {
  try {
    const parsed = JSON.parse(Buffer.from(String(encodedId), 'base64url').toString('utf8'));
    return parsed?.t ?? null;
  } catch {
    return null;
  }
}

export async function ensureTerritoryAvailability(client, appId, excludedTerritories) {
  const excludedSet = new Set(excludedTerritories.map((t) => String(t).toUpperCase()));
  let existing = null;
  try {
    existing = await client.get(`/v2/appAvailabilities/${encodeURIComponent(appId)}`);
  } catch (error) {
    if (!(error instanceof AscApiError && error.status === 404)) throw error;
  }

  if (!existing?.data) {
    const { data: territories } = await fetchPaginated(client, '/v1/territories?limit=200');
    const territoryRefs = [];
    const included = [];
    for (const territory of territories) {
      const code = territory.id;
      const localId = `\${${code}}`;
      territoryRefs.push({ type: 'territoryAvailabilities', id: localId });
      included.push({
        type: 'territoryAvailabilities',
        id: localId,
        attributes: {
          available: !excludedSet.has(code),
        },
        relationships: {
          territory: {
            data: { type: 'territories', id: code },
          },
        },
      });
    }
    await client.post('/v2/appAvailabilities', {
      data: {
        type: 'appAvailabilities',
        attributes: { availableInNewTerritories: true },
        relationships: {
          app: { data: { type: 'apps', id: appId } },
          territoryAvailabilities: { data: territoryRefs },
        },
      },
      included,
    });
    return { action: 'created_availability', totalTerritories: territories.length, excluded: [...excludedSet] };
  }

  const { data: currentTerritories } = await fetchPaginated(
    client,
    `/v2/appAvailabilities/${encodeURIComponent(appId)}/territoryAvailabilities?limit=200`,
  );
  let updated = 0;
  for (const item of currentTerritories) {
    const code = item.relationships?.territory?.data?.id ?? decodeTerritoryCode(item.id);
    if (!code) continue;
    const expected = !excludedSet.has(code);
    if (item.attributes?.available !== expected) {
      await client.patch(`/v1/territoryAvailabilities/${encodeURIComponent(item.id)}`, {
        data: {
          type: 'territoryAvailabilities',
          id: item.id,
          attributes: { available: expected },
        },
      });
      updated += 1;
    }
  }
  return {
    action: updated > 0 ? 'updated_availability' : 'availability_unchanged',
    totalTerritories: currentTerritories.length,
    updated,
    excluded: [...excludedSet],
  };
}

async function confirmWrite(write, verify) {
  try {
    return await write();
  } catch (error) {
    if (!isUncertain(error)) throw error;
    // A lost response does not prove a write failed. Never re-send it here.
    const confirmed = await verify().catch(() => null);
    if (!confirmed) throw error;
    return confirmed;
  }
}

export async function attachBuildToVersion({
  client,
  bundleId,
  shortVersion,
  buildNumber,
  timeoutMs = 15 * 60 * 1000,
  pollIntervalMs = 15 * 1000,
  sleepImpl = defaultSleep,
  nowMs = () => Date.now(),
  onProgress,
}) {
  if (!client) throw new Error('ASC client is required.');
  if (!shortVersion || !buildNumber) throw new Error('Both shortVersion and buildNumber are required.');
  const app = await fetchAppRecord(client, bundleId);
  const { version } = await fetchEditableVersionParts(client, app.id, shortVersion);
  const deadline = nowMs() + Math.max(0, Number(timeoutMs) || 0);

  let matchedBuild = null;
  while (true) {
    const params = new URLSearchParams({
      'filter[app]': app.id,
      'filter[version]': String(buildNumber),
      'filter[preReleaseVersion.version]': String(shortVersion),
      include: 'preReleaseVersion',
      limit: '10',
    });
    const resp = await client.get(`/v1/builds?${params.toString()}`, { deadline });
    const builds = resp?.data ?? [];
    matchedBuild = builds[0] ?? null;
    const state = matchedBuild?.attributes?.processingState;
    if (state === 'VALID') break;
    if (state === 'FAILED' || state === 'INVALID') {
      throw new Error(`Build ${shortVersion} (${buildNumber}) failed App Store Connect processing (${state}).`);
    }
    if (nowMs() >= deadline) {
      throw new Error(`Timed out waiting for build ${shortVersion} (${buildNumber}) (last state: ${state ?? 'NOT_FOUND'}).`);
    }
    if (typeof onProgress === 'function') {
      onProgress(`Waiting for build ${shortVersion} (${buildNumber}) processing (state: ${state ?? 'NOT_FOUND'})...`);
    }
    await sleepImpl(Math.min(pollIntervalMs, deadline - nowMs()));
  }

  const connection = `/v1/appStoreVersions/${encodeURIComponent(version.id)}/relationships/build`;
  await confirmWrite(
    () => client.patch(connection, { data: { type: 'builds', id: matchedBuild.id } }),
    async () => (await client.get(connection))?.data?.id === matchedBuild.id,
  );

  return {
    appId: app.id,
    versionId: version.id,
    versionString: shortVersion,
    buildId: matchedBuild.id,
    buildNumber: matchedBuild.attributes?.version ?? String(buildNumber),
    usesNonExemptEncryption: matchedBuild.attributes?.usesNonExemptEncryption ?? null,
    attached: true,
  };
}

export async function uploadScreenshotsToSet({
  client,
  bundleId,
  shortVersion,
  locale,
  displayType,
  dir,
  replace = false,
  timeoutMs = 3 * 60 * 1000,
  pollIntervalMs = 3 * 1000,
  fetchImpl = globalThis.fetch,
  sleepImpl = defaultSleep,
  nowMs = () => Date.now(),
}) {
  if (!client) throw new Error('ASC client is required.');
  if (!displayType) throw new Error('--display-type is required (e.g. APP_IPHONE_67 or APP_IPAD_PRO_3GEN_129).');
  if (!dir || !fs.existsSync(dir)) throw new Error(`Screenshot directory not found: ${dir}`);

  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) throw new Error('Invalid screenshot timeout.');
  const files = fs
    .readdirSync(dir)
    .filter((f) => /\.(png|jpe?g)$/i.test(f) && !f.startsWith('.'))
    .sort((a, b) => a.localeCompare(b, 'en'));
  if (files.length === 0) throw new Error(`No PNG/JPEG screenshots found in ${dir}`);
  if (files.length > 10) throw new Error(`App Store allows at most 10 screenshots per set (found ${files.length}).`);

  const app = await fetchAppRecord(client, bundleId);
  const { version, localizations } = await fetchEditableVersionParts(client, app.id, shortVersion);
  const verLoc = localizations.find((l) => l.attributes?.locale === locale);
  if (!verLoc) {
    throw new Error(`Version localization "${locale}" not found on version ${version.attributes?.versionString}. Run sync-metadata first.`);
  }

  const setsPath = `/v1/appStoreVersionLocalizations/${encodeURIComponent(verLoc.id)}/appScreenshotSets?limit=50&include=appScreenshots`;
  const setsResp = await fetchPaginated(client, setsPath);
  const findSet = (response) => response.data.find((s) => s.attributes?.screenshotDisplayType === displayType);
  let targetSet = findSet(setsResp);
  if (!targetSet) {
    targetSet = await confirmWrite(
      async () => (await client.post('/v1/appScreenshotSets', {
        data: {
          type: 'appScreenshotSets',
          attributes: { screenshotDisplayType: displayType },
          relationships: { appStoreVersionLocalization: { data: { type: 'appStoreVersionLocalizations', id: verLoc.id } } },
        },
      })).data,
      async () => findSet(await fetchPaginated(client, setsPath)),
    );
  } else if (replace) {
    const existingIds = (targetSet.relationships?.appScreenshots?.data ?? []).map((r) => r.id);
    for (const id of existingIds) {
      const resource = `/v1/appScreenshots/${encodeURIComponent(id)}`;
      await confirmWrite(
        () => client.request('DELETE', resource),
        async () => client.get(resource).then(() => false, (error) => error.status === 404),
      );
    }
  }

  const uploaded = [];
  for (const fileName of files) {
    const filePath = path.join(dir, fileName);
    const bytes = fs.readFileSync(filePath);
    const md5Hex = crypto.createHash('md5').update(bytes).digest('hex');

    const deadline = nowMs() + timeoutMs;
    const reserve = await confirmWrite(
      () => client.post('/v1/appScreenshots', {
        data: {
          type: 'appScreenshots',
          attributes: { fileName, fileSize: bytes.length },
          relationships: { appScreenshotSet: { data: { type: 'appScreenshotSets', id: targetSet.id } } },
        },
      }, { deadline }),
      async () => {
        // Listing cannot prove which writer reserved a matching filename.
        const set = `/v1/appScreenshotSets/${encodeURIComponent(targetSet.id)}/appScreenshots`;
        await fetchPaginated(client, set);
        return false;
      },
    );
    const shotId = reserve.data.id;
    const shotPath = `/v1/appScreenshots/${encodeURIComponent(shotId)}`;
    const ops = reserve.data.attributes?.uploadOperations ?? [];
    if (!ops.length) throw new Error(`Missing upload operations for ${fileName}.`);
    for (const op of ops) {
      const headers = {};
      for (const h of op.requestHeaders ?? []) {
        if (h?.name && h?.value !== undefined) headers[h.name] = h.value;
      }
      if (!Number.isSafeInteger(op.offset) || !Number.isSafeInteger(op.length) ||
          op.offset < 0 || op.length <= 0 || op.offset + op.length > bytes.length) {
        throw new Error(`Invalid upload range for ${fileName}.`);
      }
      const chunk = bytes.subarray(op.offset, op.offset + op.length);
      const signal = timeoutSignal(Math.min(60_000, deadline - nowMs()));
      await confirmWrite(async () => {
        const response = await fetchImpl(op.url, { method: op.method || 'PUT', headers, body: chunk, signal, redirect: 'error' });
        await response.body?.cancel();
        if (!response.ok) {
          throw Object.assign(new Error(`Screenshot chunk upload failed for ${fileName} (HTTP ${response.status}).`), { status: response.status });
        }
      }, async () => {
        // The ASC delivery state cannot confirm one particular PUT.
        await client.get(shotPath);
        return false;
      });
    }

    await confirmWrite(
      () => client.patch(shotPath, {
        data: { type: 'appScreenshots', id: shotId, attributes: { sourceFileChecksum: md5Hex, uploaded: true } },
      }, { deadline }),
      async () => {
        const attrs = (await client.get(shotPath))?.data?.attributes;
        return attrs?.sourceFileChecksum === md5Hex &&
          ['UPLOAD_COMPLETE', 'PROCESSING', 'COMPLETE'].includes(attrs?.assetDeliveryState?.state);
      },
    );
    let deliveryState = '';
    while (true) {
      const check = await client.get(shotPath, { deadline });
      const stateObj = check?.data?.attributes?.assetDeliveryState;
      deliveryState = stateObj?.state ?? '';
      if (deliveryState === 'COMPLETE') break;
      if (deliveryState === 'FAILED') {
        const errs = (stateObj?.errors ?? []).map((e) => e.description || e.code).join('; ');
        throw new Error(`Apple rejected screenshot ${fileName}: ${errs || 'FAILED'}`);
      }
      if (nowMs() >= deadline) {
        throw new Error(`Timed out waiting for screenshot ${fileName} processing (last state: ${deliveryState}).`);
      }
      await sleepImpl(Math.min(pollIntervalMs, deadline - nowMs()));
    }

    uploaded.push({ id: shotId, fileName, bytes: bytes.length, state: deliveryState });
  }

  return {
    appId: app.id,
    versionId: version.id,
    locale,
    displayType,
    screenshotSetId: targetSet.id,
    uploaded,
  };
}
