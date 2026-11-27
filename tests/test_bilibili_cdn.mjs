// Node mocks exercise request rewriting and lifecycle guards, not a real browser.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const workerSource = await readFile(new URL('../integrations/artalk-bilibili-sw.js', import.meta.url), 'utf8');
const helperSource = await readFile(new URL('../integrations/bilibili-cdn.js', import.meta.url), 'utf8');
const pageURL = 'https://blog.example/posts/hello/';
const scriptURL = 'https://blog.example/artalk-bilibili-sw.js';
const worker = { scriptURL };
const otherWorker = { scriptURL: 'https://blog.example/pwa.js' };

function mockWorker() {
  const handlers = new Map();
  const requests = [];
  const opaqueResponse = { type: 'opaque', status: 0 };
  const corsResponse = { type: 'cors', status: 200 };
  const lifecycle = [];
  vm.runInNewContext(workerSource, {
    URL, Request,
    fetch: async (request) => {
      requests.push(request);
      return request.mode === 'no-cors' ? opaqueResponse : corsResponse;
    },
    self: {
      addEventListener: (name, handler) => handlers.set(name, handler),
      skipWaiting: async () => { lifecycle.push('skipWaiting'); },
      clients: { claim: async () => { lifecycle.push('claim'); } },
    },
  });
  return { handlers, requests, opaqueResponse, corsResponse, lifecycle };
}

function imageRequest(url, { destination = 'image', ...options } = {}) {
  const request = new Request(url, {
    mode: 'no-cors', credentials: 'include', referrer: pageURL,
    referrerPolicy: 'strict-origin-when-cross-origin', ...options,
  });
  // Node cannot originate an <img> request, so only its destination is mocked.
  Object.defineProperty(request, 'destination', { value: destination });
  return request;
}

function mockPage({ controller = null, registrations = [], register, secure = true,
                    href = pageURL, supported = true } = {}) {
  const listeners = new Set();
  const calls = [];
  const registration = { scope: 'https://blog.example/', active: worker };
  const sw = {
    controller,
    // A ready registration does not mean that this document is controlled.
    ready: Promise.resolve(registration),
    getRegistrations: async () => registrations,
    register: async (...args) => {
      calls.push(args);
      return register ? register(...args) : registration;
    },
    addEventListener: (name, listener) => {
      assert.equal(name, 'controllerchange'); listeners.add(listener);
    },
    removeEventListener: (name, listener) => {
      assert.equal(name, 'controllerchange'); listeners.delete(listener);
    },
  };
  const context = {
    URL, setTimeout, clearTimeout, isSecureContext: secure,
    location: new URL(href), navigator: supported ? { serviceWorker: sw } : {},
  };
  // Remove only the ESM export for VM execution; no browser globals are patched.
  assert.match(helperSource, /export async function prepareBilibiliCDN/);
  vm.runInNewContext(helperSource.replace('export async function', 'async function') +
    '\nglobalThis.prepare = prepareBilibiliCDN;', context);
  const control = (value) => {
    sw.controller = value;
    for (const listener of [...listeners]) listener();
  };
  return { prepare: context.prepare, sw, calls, registration, listeners, control };
}

test('CDN images keep URL, mode and response while omitting referrer and credentials', async () => {
  const mock = mockWorker();
  for (const [url, mode] of [
    ['https://i0.hdslb.com/bfs/emote/a.gif?x=1', 'no-cors'],
    ['https://i2.hdslb.com/bfs/garb/b.png', 'cors'],
  ]) {
    const original = imageRequest(url, { mode, cache: 'no-cache', headers: { Accept: 'image/*' } });
    let response;
    mock.handlers.get('fetch')({ request: original, respondWith: (value) => { response = value; } });
    assert.equal(await response, mode === 'no-cors' ? mock.opaqueResponse : mock.corsResponse);
    const rewritten = mock.requests.at(-1);
    assert.equal(rewritten.url, original.url);
    assert.equal(rewritten.mode, original.mode);
    assert.equal(rewritten.cache, original.cache);
    assert.equal(rewritten.headers.get('Accept'), 'image/*');
    assert.equal(rewritten.referrer, '');
    assert.equal(rewritten.referrerPolicy, 'no-referrer');
    assert.equal(rewritten.credentials, 'omit');
    assert.equal(original.referrer, pageURL);
    assert.equal(original.credentials, 'include');
  }
});

test('non-target resources are left to the browser, including deceptive hostnames', () => {
  const mock = mockWorker();
  const target = 'https://i0.hdslb.com/bfs/emote/a.png';
  const requests = [
    imageRequest(target, { method: 'POST' }),
    imageRequest(target, { destination: 'script' }),
    imageRequest('http://i0.hdslb.com/bfs/emote/a.png'),
    imageRequest('https://evilhdslb.com/bfs/emote/a.png'),
    imageRequest('https://i0.hdslb.com.evil.example/bfs/emote/a.png'),
    imageRequest('https://hdslb.com/bfs/emote/a.png'),
    imageRequest('https://i0.hdslb.com/bfs/face/a.png'),
    imageRequest('https://i0.hdslb.com/bfs/emoticons/a.png'),
    imageRequest('https://blog.example/bfs/emote/a.png'),
  ];
  for (const request of requests) {
    mock.handlers.get('fetch')({ request, respondWith: () => assert.fail('Unexpected interception') });
  }
  assert.equal(mock.requests.length, 0);
});

test('a new dedicated worker activates and claims first-visit clients', async () => {
  const mock = mockWorker();
  for (const name of ['install', 'activate']) {
    let pending;
    mock.handlers.get(name)({ waitUntil: (value) => { pending = value; } });
    await pending;
  }
  assert.deepEqual(mock.lifecycle, ['skipWaiting', 'claim']);
});

test('first visit waits for the matching controller even when ready is already resolved', async () => {
  const mock = mockPage();
  let settled = false;
  const prepared = mock.prepare().then((result) => { settled = true; return result; });
  await new Promise(setImmediate);
  assert.equal(mock.calls.length, 1);
  assert.equal(mock.calls[0][0], scriptURL);
  assert.equal(mock.calls[0][1].scope, 'https://blog.example/');
  assert.equal(settled, false);
  assert.equal(mock.listeners.size, 1);
  mock.control(worker);
  assert.equal(await prepared, mock.registration);
  assert.equal(mock.listeners.size, 0);
});

test('an already matching controller returns without awaiting another event', async () => {
  const mock = mockPage({ controller: worker });
  assert.equal(await mock.prepare(), mock.registration);
  assert.equal(mock.listeners.size, 0);
});

test('foreign active, waiting or installing workers are refused before registration', async (t) => {
  for (const state of ['active', 'waiting', 'installing']) {
    await t.test(state, async () => {
      const mock = mockPage({ registrations: [{ scope: 'https://blog.example/', [state]: otherWorker }] });
      await assert.rejects(mock.prepare(), /已有其他 Service Worker.*pwa\.js/);
      assert.equal(mock.calls.length, 0);
    });
  }
});

test('a foreign current controller or overlapping narrower registration is not replaced', async () => {
  for (const options of [
    { controller: otherWorker },
    { registrations: [{ scope: 'https://blog.example/app/', active: otherWorker }] },
  ]) {
    const mock = mockPage(options);
    await assert.rejects(mock.prepare(), /合并到现有 worker/);
    assert.equal(mock.calls.length, 0);
  }
});

test('a different controller appearing during installation fails instead of reporting ready', async () => {
  const mock = mockPage();
  const prepared = mock.prepare();
  await new Promise(setImmediate);
  mock.control(otherWorker);
  await assert.rejects(prepared, /已有其他 Service Worker/);
  assert.equal(mock.listeners.size, 0);
});

test('controller timeout rejects and removes its listener', async () => {
  const mock = mockPage();
  await assert.rejects(mock.prepare({ timeoutMs: 20 }), /超时/);
  assert.equal(mock.listeners.size, 0);
});

test('registration timeout also rejects without waiting indefinitely', async () => {
  const mock = mockPage({ register: () => new Promise(() => {}) });
  await assert.rejects(mock.prepare({ timeoutMs: 20 }), /超时/);
  assert.equal(mock.listeners.size, 0);
});

test('invalid environment, cross-origin scripts and uncovered scopes fail before registration', async () => {
  for (const [environment, options, pattern] of [
    [{ secure: false }, {}, /HTTPS/],
    [{ href: 'http://blog.example/' }, {}, /HTTPS/],
    [{ supported: false }, {}, /Service Worker/],
    [{}, { scriptURL: 'https://cdn.example/artalk-bilibili-sw.js' }, /同源/],
    [{}, { scope: '/another/' }, /scope/],
    [{}, { timeoutMs: Infinity }, /timeoutMs/],
  ]) {
    const mock = mockPage(environment);
    await assert.rejects(mock.prepare(options), pattern);
    assert.equal(mock.calls.length, 0);
  }
});
