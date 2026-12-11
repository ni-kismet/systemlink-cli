const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function setup(clipboard) {
  const timers = new Map();
  const alerts = [];
  const errors = [];
  let now = 0;
  let nextTimer = 0;
  const makeButton = (label) => ({
    textContent: label,
    classList: { add() {}, remove() {} },
    setAttribute() {},
    getAttribute() { return 'install command'; },
    addEventListener(_event, listener) { this.click = listener; },
  });
  const install = makeButton('Copy install');
  const generated = makeButton('');
  let status;
  const parent = { classList: { contains() { return false; } }, insertBefore() {} };
  const pre = {
    parentElement: parent,
    parentNode: parent,
    textContent: 'example',
    querySelector() { return { textContent: 'example' }; },
  };
  const document = {
    documentElement: { dataset: {} },
    body: { appendChild(element) { status = element; } },
    querySelector() { return null; },
    querySelectorAll(selector) {
      if (selector === '[data-copy]') return [install];
      if (selector === '.docs-content pre, .code-block pre') return [pre];
      return [];
    },
    createElement(tag) {
      return tag === 'button' ? generated : {
        textContent: '',
        attributes: {},
        appendChild() {},
        setAttribute(name, value) { this.attributes[name] = value; },
      };
    },
  };
  const advance = (ms) => {
    now += ms;
    for (const [id, timer] of timers) {
      if (timer.at <= now) {
        timers.delete(id);
        timer.callback();
      }
    }
  };
  const source = fs.readFileSync(path.join(__dirname, '../../site/site.js'), 'utf8');
  vm.runInNewContext(source, {
    document,
    navigator: { clipboard },
    localStorage: { getItem() { return null; } },
    window: { alert(message) { alerts.push(message); } },
    console: { error(...args) { errors.push(args); } },
    setTimeout(callback, delay) {
      const id = ++nextTimer;
      timers.set(id, { callback, at: now + delay });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
  });
  return { install, generated, advance, alerts, errors, status };
}

test('repeated copies restore each button label after the last click', async () => {
  const { install, generated, advance } = setup({ writeText: async () => {} });
  for (const button of [install, generated]) button.click();
  await new Promise(setImmediate);
  advance(800);
  for (const button of [install, generated]) button.click();
  await new Promise(setImmediate);
  advance(800);
  assert.equal(install.textContent, 'Copied');
  assert.equal(generated.textContent, 'Copied');
  advance(800);
  assert.equal(install.textContent, 'Copy install');
  assert.equal(generated.textContent, 'Copy');
});

test('both copy buttons provide successful copy feedback in a live status region', async () => {
  const { install, generated, status } = setup({ writeText: async () => {} });
  assert.equal(status.attributes.role, 'status');
  assert.equal(status.attributes['aria-live'], 'polite');
  for (const button of [install, generated, generated]) {
    button.click();
    assert.equal(status.textContent, '');
    await new Promise(setImmediate);
    assert.equal(status.textContent, 'Copied to clipboard.');
  }
});

test('missing or rejected clipboard access reports failure and permits recovery', async () => {
  const missing = setup(undefined);
  for (const button of [missing.install, missing.generated]) button.click();
  assert.equal(missing.alerts.length, 2);
  assert.ok(missing.alerts.every((message) => /Copy failed.*manually/.test(message)));
  assert.equal(missing.errors.length, 2);
  assert.equal(missing.install.textContent, 'Copy install');
  assert.equal(missing.generated.textContent, 'Copy');

  let reject = false;
  const fixture = setup({
    writeText: async () => {
      if (reject) throw new Error('Permission denied');
    },
  });
  fixture.generated.click();
  await new Promise(setImmediate);
  assert.equal(fixture.generated.textContent, 'Copied');
  reject = true;
  fixture.generated.click();
  await new Promise(setImmediate);
  assert.match(fixture.alerts[0], /Copy failed.*manually/);
  assert.equal(fixture.status.textContent, '');
  assert.equal(fixture.errors.length, 1);
  assert.equal(fixture.generated.textContent, 'Copy');
  fixture.advance(1600);
  assert.equal(fixture.generated.textContent, 'Copy');
  reject = false;
  fixture.generated.click();
  await new Promise(setImmediate);
  assert.equal(fixture.generated.textContent, 'Copied');
  fixture.advance(1600);
  assert.equal(fixture.generated.textContent, 'Copy');
});

test('an older copy result does not override newer feedback', async () => {
  const pending = [];
  const fixture = setup({
    writeText: () => new Promise((resolve, reject) => pending.push({ resolve, reject })),
  });
  fixture.install.click();
  fixture.install.click();
  pending[1].reject(new Error('Permission denied'));
  await new Promise(setImmediate);
  assert.equal(fixture.install.textContent, 'Copy install');
  assert.equal(fixture.alerts.length, 1);
  pending[0].resolve();
  await new Promise(setImmediate);
  assert.equal(fixture.install.textContent, 'Copy install');
  assert.equal(fixture.status.textContent, '');

  fixture.install.click();
  fixture.install.click();
  pending[3].resolve();
  await new Promise(setImmediate);
  assert.equal(fixture.install.textContent, 'Copied');
  pending[2].reject(new Error('Permission denied'));
  await new Promise(setImmediate);
  assert.equal(fixture.install.textContent, 'Copied');
  assert.equal(fixture.alerts.length, 2);
  fixture.advance(1600);
  assert.equal(fixture.install.textContent, 'Copy install');
});

test('command filtering works without a global character shortcut', () => {
  const documentEvents = [];
  const filter = {
    value: 'asset',
    addEventListener(event, listener) { if (event === 'input') this.input = listener; },
  };
  const cards = [{ textContent: 'Asset commands' }, { textContent: 'System commands' }];
  const document = {
    documentElement: { dataset: {} },
    body: { appendChild() {} },
    createElement() { return { setAttribute() {} }; },
    querySelector(selector) { return selector === '[data-cmd-filter]' ? filter : null; },
    querySelectorAll(selector) { return selector === '.cmd-group' ? cards : []; },
    addEventListener(event) { documentEvents.push(event); },
  };
  const source = fs.readFileSync(path.join(__dirname, '../../site/site.js'), 'utf8');
  vm.runInNewContext(source, {
    document,
    localStorage: { getItem() { return null; } },
  });
  filter.input();
  assert.deepEqual(cards.map((card) => card.hidden), [false, true]);
  assert.ok(!documentEvents.includes('keydown'));
  const commands = fs.readFileSync(path.join(__dirname, '../../site/commands.html'), 'utf8');
  assert.ok(!commands.includes('Filter commands… (/)'));
});
