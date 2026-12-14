'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');

const {formatMarginRatio} = require('./risk-format.js');

test('margin ratio formatting preserves both sides of the liquidation boundary', () => {
  assert.equal(formatMarginRatio(99.99833), '<100.00');
  assert.equal(formatMarginRatio(100), '100.00');
  assert.equal(formatMarginRatio(100.00167), '>100.00');
});

test('margin ratio formatting retains ordinary two-decimal values', () => {
  assert.equal(formatMarginRatio(42.123), '42.12');
  assert.equal(formatMarginRatio(101.234), '101.23');
});

test('rounded ratio respects the eight-decimal account buffer', () => {
  assert.equal(formatMarginRatio(99.999999986, 0), '100.00');
  assert.equal(formatMarginRatio(100.000000014, 0), '100.00');
  assert.equal(formatMarginRatio(100, 0.00000001), '<100.00');
  assert.equal(formatMarginRatio(100, -0.00000001), '>100.00');
  assert.equal(formatMarginRatio(99.999999986), '<100.00');
  assert.equal(formatMarginRatio(100.000000014, null), '>100.00');
});
