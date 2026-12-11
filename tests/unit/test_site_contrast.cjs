const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

test('light-theme accent text meets contrast requirements on site surfaces', () => {
  const css = fs.readFileSync(path.join(__dirname, '../../site/style.css'), 'utf8');
  const light = css.match(/:root\[data-theme="light"\]\s*\{([^}]+)\}/)[1];
  const token = (name) => light.match(new RegExp(`--${name}:\\s*([^;]+);`))[1].trim();
  const hex = (value) => value.match(/[a-f\d]{2}/gi).map((part) => parseInt(part, 16));
  const luminance = (color) => color.map((value) => {
    const channel = value / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  }).reduce((total, value, index) => total + value * [0.2126, 0.7152, 0.0722][index], 0);
  const contrast = (a, b) => {
    const values = [luminance(a), luminance(b)].sort((x, y) => x - y);
    return (values[1] + 0.05) / (values[0] + 0.05);
  };
  const accent = hex(token('accent'));
  const hover = hex(token('accent-hover'));
  const onAccent = hex(token('on-accent'));
  const soft = token('accent-soft').match(/[\d.]+/g).map(Number);
  for (const name of ['bg', 'bg-2', 'bg-3', 'code-bg']) {
    const background = hex(token(name));
    const softBackground = background.map((channel, index) =>
      soft[index] * soft[3] + channel * (1 - soft[3]));
    assert.ok(contrast(accent, background) >= 4.5, `accent on ${name}`);
    assert.ok(contrast(hover, background) >= 4.5, `hover on ${name}`);
    assert.ok(contrast(accent, softBackground) >= 4.5, `accent on soft ${name}`);
  }
  assert.ok(contrast(onAccent, accent) >= 4.5, 'text on accent');
  assert.ok(contrast(onAccent, hover) >= 4.5, 'text on hover');
});
