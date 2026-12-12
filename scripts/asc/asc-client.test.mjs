import test from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {
  createAscClient, fetchPaginated, uploadScreenshotsToSet, attachBuildToVersion,
} from './asc-client.mjs';

const { privateKey } = crypto.generateKeyPairSync('ec', { namedCurve: 'P-256' });
const key = { issuerId: 'test', keyId: 'test', privateKeyPem: privateKey, baseUrl: 'https://example.invalid' };
const reply = (data, status = 200) => new Response(JSON.stringify(data), { status });

test('ASC reads retry rate limits, follow pages and refuse cycles and cross-origin continuations', async () => {
  const calls = [];
  const responses = [
    reply({}, 429), reply({}, 503), reply({ data: [1], links: { next: '/p2' } }), reply({ data: [2] }),
  ];
  const client = createAscClient({
    ...key, sleepImpl: async () => {},
    fetchImpl: async (url, opts) => {
      assert.ok(opts.signal instanceof AbortSignal);
      calls.push(url);
      return responses.shift();
    },
  });
  assert.deepEqual((await fetchPaginated(client, '/p1')).data, [1, 2]);
  await assert.rejects(client.get('https://other.invalid/p3'), /origin/);
  assert.equal(calls.length, 4);
  const cycle = { get: async () => ({ links: { next: '/p1' } }) };
  await assert.rejects(fetchPaginated(cycle, '/p1'), /repeated/);
});

test('an uncertain write is attempted only once and response reads have a deadline', async (t) => {
  let calls = 0;
  const client = createAscClient({
    ...key, requestTimeoutMs: 20,
    fetchImpl: async (url, { signal }) => {
      calls++;
      return { ok: true, text: () => new Promise((resolve, reject) => {
        const timer = setTimeout(resolve, 2000);
        signal.addEventListener('abort', () => { clearTimeout(timer); reject(signal.reason); });
      }) };
    },
  });
  await assert.rejects(client.post('/v1/apps', {}), /outcome unknown/);
  assert.equal(calls, 1);
});

function mockClient(getResource) {
  return {
    async get(url) {
      if (url.startsWith('/v1/apps?')) return { data: [{ id: 'app' }] };
      if (url.startsWith('/v1/apps/app/appStoreVersions?')) return {
        data: [{ id: 'version', attributes: { versionString: '1.0' },
          relationships: { appStoreVersionLocalizations: { data: [{ id: 'loc' }] } } }],
        included: [{ type: 'appStoreVersionLocalizations', id: 'loc', attributes: { locale: 'zh' } }],
      };
      if (url.includes('/appScreenshotSets?')) return {
        data: [{ id: 'set', attributes: { screenshotDisplayType: 'PHONE' } }],
      };
      return getResource(url);
    },
    async patch() { throw new DOMException('Lost response', 'TimeoutError'); },
  };
}

test('lost build assignment response requires an exact readback before success', async () => {
  for (const id of ['target', 'other']) {
    let reads = 0;
    const client = mockClient((url) => {
      if (url.startsWith('/v1/builds?')) return { data: [{ id: 'target', attributes: { processingState: 'VALID' } }] };
      assert.equal(url, '/v1/appStoreVersions/version/relationships/build');
      reads++;
      return { data: { id } };
    });
    const work = attachBuildToVersion({ client, shortVersion: '1.0', buildNumber: '1', bundleId: 'test' });
    if (id === 'target') assert.equal((await work).attached, true);
    else await assert.rejects(work, /Lost response/);
    assert.equal(reads, 1);
  }
});

test('ambiguous chunk is read back once and never sent twice or finalized', async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'asc-test-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.writeFileSync(path.join(dir, 'example.png'), Buffer.from([0,1,2,3]));
  const calls = [];
  const client = mockClient((url) => { calls.push(url); return { data: {} }; });
  client.post = async () => ({ data: { id: 'shot', attributes: { uploadOperations: [
    { url: 'https://upload.invalid/1', offset: 0, length: 2 },
    { url: 'https://upload.invalid/2', offset: 2, length: 2 },
  ] } } });
  client.patch = async () => assert.fail('must not finalize an ambiguous upload');
  const options = { client, bundleId: 'test', shortVersion: '1.0', locale: 'zh', displayType: 'PHONE', dir };
  await assert.rejects(uploadScreenshotsToSet({
    ...options, fetchImpl: async (url, { body, signal }) => {
      assert.ok(signal instanceof AbortSignal);
      calls.push([...body]);
      if (calls.length === 1) return { ok: true };
      throw new DOMException('lost upload', 'TimeoutError');
    },
  }), /lost upload/);
  assert.deepEqual(calls, [[0,1], [2,3], '/v1/appScreenshots/shot']);
});
