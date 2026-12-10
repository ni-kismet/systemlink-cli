const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('repeated copies restore each button label after the last click', async () => {
  const timers = new Map();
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
  const parent = { classList: { contains() { return false; } }, insertBefore() {} };
  const pre = {
    parentElement: parent,
    parentNode: parent,
    textContent: 'example',
    querySelector() { return { textContent: 'example' }; },
  };
  const document = {
    documentElement: { dataset: {} },
    querySelector() { return null; },
    querySelectorAll(selector) {
      if (selector === '[data-copy]') return [install];
      if (selector === '.docs-content pre, .code-block pre') return [pre];
      return [];
    },
    createElement(tag) {
      return tag === 'button' ? generated : { appendChild() {} };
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
    navigator: { clipboard: { writeText: async () => {} } },
    localStorage: { getItem() { return null; } },
    setTimeout(callback, delay) {
      const id = ++nextTimer;
      timers.set(id, { callback, at: now + delay });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
  });

  for (const button of [install, generated]) button.click();
  await Promise.resolve();
  advance(800);
  for (const button of [install, generated]) button.click();
  await Promise.resolve();
  advance(800);
  assert.equal(install.textContent, 'Copied');
  assert.equal(generated.textContent, 'Copied');
  advance(800);
  assert.equal(install.textContent, 'Copy install');
  assert.equal(generated.textContent, 'Copy');
});
