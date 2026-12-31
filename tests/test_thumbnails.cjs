const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const minute = 60 * 1000;
const settle = () => new Promise(setImmediate);

function setup({live = true, refresh} = {}) {
  let now = 0, nextTimer = 0;
  const timers = new Map(), listeners = {}, requests = [];
  const document = {hidden: false, addEventListener(name, callback, capture) {
    if (name === 'error') assert.equal(capture, true);
    listeners[name] = callback;
  }};
  const navigator = {onLine: true};
  const window = {addEventListener(name, callback) { listeners[name] = callback; }};
  const context = vm.createContext({window, document, navigator, Date: {now: () => now},
    setTimeout(callback, delay) {
      const id = ++nextTimer;
      timers.set(id, {callback, at: now + delay});
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
  });
  vm.runInContext(readFileSync(join(__dirname, '../replylane/static/thumbnails.js'), 'utf8'), context);
  const thumbnails = window.createPostThumbnails({
    canRefresh: () => live,
    refresh: async () => {
      requests.push(now);
      if (refresh) await refresh({thumbnails, fail});
      else thumbnails.retry(); // The successful app refresh clears failed URLs before rendering.
    },
  });
  function fail(source, marked = true) {
    const image = {src: source, alt: 'Caption', matches: () => marked, getAttribute() { return this.src; }};
    listeners.error({target: image});
    return image;
  }
  async function advance(duration) {
    const end = now + duration;
    let steps = 0;
    while (true) {
      const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
      if (!next || next[1].at > end) break;
      assert.ok(++steps < 100, 'Automatic recovery must not spin');
      now = next[1].at;
      timers.delete(next[0]);
      next[1].callback();
      await settle();
    }
    now = end;
    await settle();
  }
  return {thumbnails, fail, advance, document, navigator, requests,
    emit: name => listeners[name](), setLive: value => { live = value; },
    timers: () => timers.size};
}

test('many failed thumbnails share one refresh and healthy images cause no polling', async () => {
  const s = setup();
  const old = 'https://cdn.example/image.jpg?expired';
  const image = s.fail(old);
  for (let i = 0; i < 50; i++) s.fail('https://cdn.example/' + i);
  assert.equal(image.src, '/static/post-unavailable.svg');
  assert.equal(image.alt, 'Caption');
  assert.equal(s.thumbnails.url(old), image.src);
  assert.equal(s.timers(), 1);
  await s.advance(0);
  assert.equal(s.requests.length, 1);
  assert.equal(s.thumbnails.url('https://cdn.example/fresh.jpg'), 'https://cdn.example/fresh.jpg');
  await s.advance(7 * 24 * 60 * minute);
  assert.equal(s.requests.length, 1);
  assert.equal(s.timers(), 0);
});

test('every later expiry recovers in the same open page without manual interaction', async () => {
  const s = setup();
  for (let cycle = 0; cycle < 4; cycle++) {
    s.fail('https://cdn.example/image.jpg?version=' + cycle);
    await s.advance(0);
    assert.equal(s.requests.length, cycle + 1);
    await s.advance(2 * 24 * 60 * minute);
  }
});

test('failed API requests retry automatically with capped exponential backoff', async () => {
  let offline = true;
  const s = setup({refresh: ({thumbnails}) => {
    if (offline) throw new Error('Instagram unavailable');
    thumbnails.retry();
  }});
  s.fail('https://cdn.example/expired.jpg');
  await s.advance(0);
  for (const delay of [minute, 2 * minute, 4 * minute, 8 * minute, 15 * minute, 15 * minute]) {
    const before = s.requests.length;
    await s.advance(delay - 1);
    assert.equal(s.requests.length, before);
    await s.advance(1);
    assert.equal(s.requests.length, before + 1);
  }
  offline = false;
  await s.advance(15 * minute);
  assert.equal(s.timers(), 0);
  const recovered = s.requests.length;
  await s.advance(24 * 60 * minute);
  s.fail('https://cdn.example/expired-again.jpg');
  await s.advance(0);
  assert.equal(s.requests.length, recovered + 1);
});

test('unchanged broken URLs back off even when every refresh API call succeeds', async () => {
  const source = 'https://cdn.example/permanently-broken.jpg';
  const s = setup({refresh: ({thumbnails, fail}) => {
    thumbnails.retry();
    fail(source); // The refreshed URL still fails when rendered.
  }});
  s.fail(source);
  await s.advance(0);
  await s.advance(7 * minute);
  assert.deepEqual(s.requests, [0, minute, 3 * minute, 7 * minute]);
  assert.equal(s.timers(), 1);
});

test('errors after a successful refresh wait for the cooldown and still retry', async () => {
  const s = setup();
  s.fail('https://cdn.example/expired');
  await s.advance(0);
  s.fail('https://cdn.example/replacement-also-broken');
  await s.advance(minute - 1);
  assert.equal(s.requests.length, 1);
  await s.advance(1);
  assert.equal(s.requests.length, 2);
});

test('a slow refresh never overlaps another refresh despite more image errors', async () => {
  let finish;
  const waiting = new Promise(resolve => { finish = resolve; });
  const s = setup({refresh: async ({thumbnails}) => { await waiting; thumbnails.retry(); }});
  s.fail('https://cdn.example/expired');
  await s.advance(0);
  for (let i = 0; i < 20; i++) s.fail('https://cdn.example/late-' + i);
  await s.advance(5 * minute);
  assert.equal(s.requests.length, 1);
  finish();
  await settle();
  assert.equal(s.timers(), 0);
});

test('hidden and offline pages resume pending recovery automatically', async () => {
  const s = setup();
  s.document.hidden = true;
  s.fail('https://cdn.example/expired');
  await s.advance(10 * minute);
  assert.equal(s.requests.length, 0);
  s.navigator.onLine = false;
  s.document.hidden = false;
  s.emit('visibilitychange');
  await s.advance(0);
  assert.equal(s.requests.length, 0);
  s.navigator.onLine = true;
  s.emit('online');
  await s.advance(0);
  assert.equal(s.requests.length, 1);
});

test('retry timers recheck connection and visibility before making requests', async () => {
  const s = setup({refresh: () => { throw new Error('Unavailable'); }});
  s.fail('https://cdn.example/expired');
  await s.advance(0);
  s.document.hidden = true;
  await s.advance(minute);
  assert.equal(s.requests.length, 1);
  assert.equal(s.timers(), 0);
  s.document.hidden = false;
  s.setLive(false);
  s.emit('visibilitychange');
  await s.advance(0);
  assert.equal(s.requests.length, 1);
  s.setLive(true);
  s.thumbnails.url('https://cdn.example/expired'); // The next normal state render.
  await s.advance(0);
  assert.equal(s.requests.length, 2);
});

test('sandbox, placeholder, local asset and unrelated image failures do not call Instagram', async () => {
  const sandbox = setup({live: false});
  sandbox.fail('https://cdn.example/expired');
  const s = setup();
  s.fail('https://cdn.example/logo', false);
  s.fail('/static/post-edit.svg');
  s.fail('/static/post-unavailable.svg');
  s.fail('');
  await sandbox.advance(60 * minute);
  await s.advance(60 * minute);
  assert.equal(sandbox.requests.length, 0);
  assert.equal(s.requests.length, 0);
});

test('manual success cancels pending recovery and allows unchanged URL retries', async () => {
  const s = setup({refresh: () => { throw new Error('Unavailable'); }});
  const source = 'https://cdn.example/image.jpg';
  s.fail(source);
  await s.advance(0);
  assert.equal(s.timers(), 1);
  s.thumbnails.retry();
  assert.equal(s.thumbnails.url(source), source);
  assert.equal(s.timers(), 0);
  await s.advance(60 * minute);
  assert.equal(s.requests.length, 1);
  for (const invalid of [undefined, '', 'javascript:alert(1)', '//other.example/image', 'http://other.example/image']) {
    assert.equal(s.thumbnails.url(invalid), '/static/post-unavailable.svg');
  }
});
