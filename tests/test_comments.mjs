// Exercise the copyable HTML fragment as a classic browser script. These mocks
// cover startup races; they do not replace testing on a deployed blog.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const html = readFileSync(new URL('../examples/comments.html', import.meta.url), 'utf8');
const inlineScripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi)]
  .filter((match) => !/\bsrc\s*=/i.test(match[1]));
assert.equal(inlineScripts.length, 1, 'The fragment must have one self-contained inline script');
const script = new vm.Script(inlineScripts[0][2], { filename: 'examples/comments.html' });
const defaultPageURL = 'https://blog.example/posts/hello/';
const manifestBase = 'https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/';

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

async function settle() {
  // Drain the short promise chains without using any real timer or network.
  for (let index = 0; index < 24; index += 1) await Promise.resolve();
}

function eventTarget(properties = {}) {
  const listeners = new Map();
  return Object.assign(properties, {
    addEventListener(type, listener) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(listener);
    },
    removeEventListener(type, listener) {
      listeners.get(type)?.delete(listener);
    },
    emit(type) {
      for (const listener of [...(listeners.get(type) || [])]) {
        listener.call(this, { type, target: this });
      }
    },
    listenerCount(type) {
      return listeners.get(type)?.size || 0;
    },
  });
}

function fakeClock() {
  let now = 1700000000000;
  let nextID = 1;
  const pending = new Map();
  class ClockDate extends Date {
    constructor(...args) { super(...(args.length ? args : [now])); }
    static now() { return now; }
  }
  return {
    Date: ClockDate,
    setTimeout(callback, delay = 0) {
      const id = nextID++;
      pending.set(id, { callback, at: now + Math.max(0, Number(delay) || 0) });
      return id;
    },
    clearTimeout(id) { pending.delete(id); },
    elapseWithoutTimers(milliseconds) { now += milliseconds; },
    async advance(milliseconds) {
      const target = now + milliseconds;
      for (;;) {
        const due = [...pending.entries()]
          .filter(([, timer]) => timer.at <= target)
          .sort((left, right) => left[1].at - right[1].at || left[0] - right[0])[0];
        if (!due) break;
        const [id, timer] = due;
        pending.delete(id);
        now = Math.max(now, timer.at);
        timer.callback();
        await settle();
      }
      now = target;
      await settle();
    },
    get pendingCount() { return pending.size; },
  };
}

function worker(scriptURL, state = 'activated') {
  return eventTarget({ scriptURL, state });
}

function page({ href = defaultPageURL, secure = true, supported = true,
                readyState = 'complete', controller = null, registrations = [],
                getRegistrations, register, initError } = {}) {
  const location = new URL(href);
  const expectedURL = new URL('/artalk-bilibili-sw.js', href).href;
  const matchingWorker = worker(expectedURL);
  const registration = {
    scope: new URL('./', expectedURL).href,
    active: matchingWorker,
    waiting: null,
    installing: null,
  };
  const clock = fakeClock();
  const initCalls = [];
  const registerCalls = [];
  const logs = [];
  let discoveryCalls = 0;
  const sw = eventTarget({
    controller,
    // Resolving ready deliberately does not grant control of this document.
    ready: Promise.resolve(registration),
    getRegistrations() {
      discoveryCalls += 1;
      return getRegistrations ? getRegistrations() : Promise.resolve(registrations);
    },
    register(...args) {
      registerCalls.push(args);
      return register ? register(...args) : Promise.resolve(registration);
    },
  });
  const document = eventTarget({ readyState, baseURI: href });
  const context = {
    URL, Promise, Date: clock.Date,
    setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
    location, isSecureContext: secure,
    navigator: supported ? { serviceWorker: sw } : {},
    document,
    console: Object.fromEntries(['info', 'warn', 'error', 'log'].map((level) =>
      [level, (...args) => logs.push({ level, args })])),
    Artalk: {
      init(config) {
        initCalls.push(config);
        if (initError) throw initError;
      },
    },
  };
  context.window = context;
  script.runInNewContext(context);
  return {
    clock, document, sw, registration, matchingWorker, expectedURL,
    initCalls, registerCalls, logs,
    get discoveryCalls() { return discoveryCalls; },
    control(controllerWorker) {
      sw.controller = controllerWorker;
      sw.emit('controllerchange');
    },
    domReady() {
      document.readyState = 'interactive';
      document.emit('DOMContentLoaded');
    },
  };
}

function assertProvider(mock, provider) {
  assert.equal(mock.initCalls.length, 1, 'Artalk must initialize exactly once');
  assert.deepEqual(Array.from(mock.initCalls[0].emoticons), [
    manifestBase + '1/' + provider + '.json',
    manifestBase + '2/' + provider + '.json',
  ]);
}

function assertCleanWait(mock, observedWorker = null) {
  assert.equal(mock.sw.listenerCount('controllerchange'), 0);
  if (observedWorker) assert.equal(observedWorker.listenerCount('statechange'), 0);
  assert.equal(mock.clock.pendingCount, 0);
}

test('a registered and ready worker still waits for activated control of this page', async () => {
  const mock = page();
  await mock.sw.ready;
  await settle();
  assert.equal(mock.registerCalls.length, 1);
  assert.equal(mock.registerCalls[0][0], mock.expectedURL);
  assert.equal(mock.initCalls.length, 0);
  await mock.clock.advance(2999);
  assert.equal(mock.initCalls.length, 0);
  mock.control(mock.matchingWorker);
  await settle();
  assertProvider(mock, 'bilibili');
  assertCleanWait(mock, mock.matchingWorker);
});

test('matching control in activating state waits for its statechange to activated', async () => {
  const mock = page();
  const activatingWorker = worker(mock.expectedURL, 'activating');
  await settle();
  mock.control(activatingWorker);
  await settle();
  assert.equal(mock.initCalls.length, 0);
  assert.equal(activatingWorker.listenerCount('statechange'), 1);
  activatingWorker.state = 'activated';
  activatingWorker.emit('statechange');
  await settle();
  assertProvider(mock, 'bilibili');
  assertCleanWait(mock, activatingWorker);
});

test('an already activated matching controller can initialize without another event', async () => {
  const controller = worker(new URL('/artalk-bilibili-sw.js', defaultPageURL).href);
  const mock = page({ controller });
  await settle();
  assertProvider(mock, 'bilibili');
  assertCleanWait(mock, controller);
});

test('registration rejection selects the repository CDN exactly once', async () => {
  const mock = page({ register: () => Promise.reject(new Error('registration failed')) });
  await settle();
  assertProvider(mock, 'cdn');
  mock.control(mock.matchingWorker);
  await mock.clock.advance(3000);
  assertProvider(mock, 'cdn');
  assertCleanWait(mock);
});

test('missing service worker support and insecure HTTP fall back before discovery', async (t) => {
  for (const [name, options] of [
    ['unsupported browser', { supported: false }],
    ['insecure public HTTP', { href: 'http://blog.example/posts/hello/', secure: false }],
  ]) {
    await t.test(name, async () => {
      const mock = page(options);
      await settle();
      assertProvider(mock, 'cdn');
      assert.equal(mock.discoveryCalls, 0);
      assert.equal(mock.registerCalls.length, 0);
      assertCleanWait(mock);
    });
  }
});

test('secure localhost HTTP uses a same-origin worker and supports native manifests', async () => {
  const mock = page({ href: 'http://localhost:1313/posts/hello/', secure: true });
  await settle();
  assert.equal(mock.registerCalls[0][0], 'http://localhost:1313/artalk-bilibili-sw.js');
  mock.control(mock.matchingWorker);
  await settle();
  assertProvider(mock, 'bilibili');
});

test('discovery timeout falls back and a late discovery never registers a worker', async () => {
  const discovery = deferred();
  const mock = page({ getRegistrations: () => discovery.promise });
  await mock.clock.advance(3000);
  assertProvider(mock, 'cdn');
  discovery.resolve([]);
  await settle();
  assert.equal(mock.registerCalls.length, 0);
  mock.control(mock.matchingWorker);
  await settle();
  assertProvider(mock, 'cdn');
  assertCleanWait(mock);
});

test('registration timeout ignores late completion and later control', async () => {
  const registration = deferred();
  const mock = page({ register: () => registration.promise });
  await settle();
  assert.equal(mock.registerCalls.length, 1);
  await mock.clock.advance(3000);
  assertProvider(mock, 'cdn');
  registration.resolve(mock.registration);
  await settle();
  mock.control(mock.matchingWorker);
  await settle();
  assertProvider(mock, 'cdn');
  assertCleanWait(mock, mock.matchingWorker);
});

test('controller timeout removes listeners and late activation cannot reinitialize', async () => {
  const mock = page();
  const activatingWorker = worker(mock.expectedURL, 'activating');
  await settle();
  mock.control(activatingWorker);
  await mock.clock.advance(3000);
  assertProvider(mock, 'cdn');
  assertCleanWait(mock, activatingWorker);
  activatingWorker.state = 'activated';
  activatingWorker.emit('statechange');
  mock.control(activatingWorker);
  await settle();
  assertProvider(mock, 'cdn');
});

test('discovery, registration and controller waiting share one three-second deadline', async () => {
  const discovery = deferred();
  const registration = deferred();
  const mock = page({
    getRegistrations: () => discovery.promise,
    register: () => registration.promise,
  });
  await mock.clock.advance(1000);
  discovery.resolve([]);
  await settle();
  await mock.clock.advance(1000);
  registration.resolve(mock.registration);
  await settle();
  await mock.clock.advance(999);
  assert.equal(mock.initCalls.length, 0);
  await mock.clock.advance(1);
  assertProvider(mock, 'cdn');
});

test('expired discovery is rejected even when the browser has delayed the timer callback', async () => {
  const discovery = deferred();
  const mock = page({ getRegistrations: () => discovery.promise });
  mock.clock.elapseWithoutTimers(3000);
  discovery.resolve([]);
  await settle();
  assertProvider(mock, 'cdn');
  assert.equal(mock.registerCalls.length, 0);
  assertCleanWait(mock);
});

test('a foreign current controller is not replaced', async () => {
  const mock = page({ controller: worker('https://blog.example/pwa.js') });
  await settle();
  assertProvider(mock, 'cdn');
  assert.equal(mock.registerCalls.length, 0);
});

test('foreign active, waiting and installing workers are not replaced', async (t) => {
  for (const state of ['active', 'waiting', 'installing']) {
    await t.test(state, async () => {
      const mock = page({ registrations: [{
        scope: 'https://blog.example/',
        [state]: worker('https://blog.example/pwa.js'),
      }] });
      await settle();
      assertProvider(mock, 'cdn');
      assert.equal(mock.registerCalls.length, 0);
    });
  }
});

test('a different worker on a narrower overlapping scope is not overwritten', async () => {
  const mock = page({ registrations: [{
    scope: 'https://blog.example/app/',
    active: worker('https://blog.example/app/pwa.js'),
  }] });
  await settle();
  assertProvider(mock, 'cdn');
  assert.equal(mock.registerCalls.length, 0);
});

test('a foreign controller arriving while waiting selects fallback and cleans listeners', async () => {
  const mock = page();
  await settle();
  mock.control(worker('https://blog.example/pwa.js'));
  await settle();
  assertProvider(mock, 'cdn');
  assertCleanWait(mock);
});

test('native selection waits for DOM readiness before initializing', async () => {
  const mock = page({ readyState: 'loading' });
  await settle();
  mock.control(mock.matchingWorker);
  await settle();
  assert.equal(mock.initCalls.length, 0);
  mock.domReady();
  assertProvider(mock, 'bilibili');
  mock.domReady();
  assertProvider(mock, 'bilibili');
});

test('DOM readiness alone does not initialize while controller selection is pending', async () => {
  const mock = page({ readyState: 'loading' });
  mock.domReady();
  await settle();
  assert.equal(mock.initCalls.length, 0);
  mock.control(mock.matchingWorker);
  await settle();
  assertProvider(mock, 'bilibili');
});

test('fallback selection also waits for DOM readiness', async () => {
  const mock = page({ readyState: 'loading', supported: false });
  await settle();
  assert.equal(mock.initCalls.length, 0);
  mock.domReady();
  assertProvider(mock, 'cdn');
});

test('control lost, replaced or no longer activated during DOM wait selects CDN', async (t) => {
  for (const condition of ['lost', 'replaced', 'not activated']) {
    await t.test(condition, async () => {
      const mock = page({ readyState: 'loading' });
      await settle();
      mock.control(mock.matchingWorker);
      await settle();
      assert.equal(mock.initCalls.length, 0);
      if (condition === 'lost') mock.control(null);
      else if (condition === 'replaced') mock.control(worker('https://blog.example/pwa.js'));
      else mock.matchingWorker.state = 'redundant';
      mock.domReady();
      assertProvider(mock, 'cdn');
    });
  }
});

test('an Artalk.init exception never causes a second initialization with another provider', async () => {
  const mock = page({ readyState: 'loading', initError: new Error('Artalk failed') });
  await settle();
  mock.control(mock.matchingWorker);
  await settle();
  mock.domReady();
  assertProvider(mock, 'bilibili');
  assert.equal(mock.logs.filter((entry) => entry.level === 'error').length, 1);
  mock.control(null);
  mock.domReady();
  await mock.clock.advance(10000);
  assertProvider(mock, 'bilibili');
});
