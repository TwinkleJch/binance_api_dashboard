'use strict';

const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const test = require('node:test');
const {runInNewContext} = require('node:vm');

const html = readFileSync(join(__dirname, 'binance-um-scenario.html'), 'utf8');
const [, source] = html.match(/<script id="review-markers">([\s\S]*?)<\/script>/);
const layoutReviewMarks = runInNewContext(source + '\nlayoutReviewMarks');

const timeX = timeMs => 66 + timeMs / 1000;
const priceY = price => 242 - (price - 90) * 10;

function checkTip(mark, trade) {
  const [tip, left, right] = mark.points;
  assert.equal(tip[0], timeX(trade.timeMs));
  assert.equal(tip[1], priceY(trade.price));
  assert.ok(left[0] < tip[0] && right[0] > tip[0]);
  assert.equal(left[1], right[1]);
  assert.ok(trade.side === 'BUY' ? tip[1] < left[1] : tip[1] > left[1]);
}

test('neighboring markers stay at their own execution times and prices regardless of size', () => {
  const trades = [
    {side:'BUY', timeMs:1000, price:98.25, quantity:1},
    {side:'BUY', timeMs:1001, price:98.75, quantity:100},
    {side:'SELL', timeMs:1002, price:99.25, quantity:10},
  ];
  const marks = layoutReviewMarks(trades, 2, timeX, priceY);
  assert.equal(marks.length, 3);
  for (const mark of marks) checkTip(mark, trades[mark.index]);
  assert.ok(marks[0].points[2][0] - marks[0].tipX < marks[1].points[2][0] - marks[1].tipX);
});

test('opposite sides at the same price and time meet tip to tip', () => {
  const trades = [
    {side:'BUY', timeMs:2000, price:102, quantity:1},
    {side:'SELL', timeMs:2000, price:102, quantity:1},
  ];
  const marks = layoutReviewMarks(trades, 0, timeX, priceY);
  assert.equal(marks.length, 2);
  assert.equal(marks.at(-1).index, 0);
  for (const mark of marks) {
    checkTip(mark, trades[mark.index]);
    assert.equal(mark.count, 1);
    assert.equal(mark.next, mark.index);
  }
});

test('a cluster cycles through only its own side at each selected order’s exact coordinates', () => {
  const trades = [
    {side:'BUY', timeMs:3000, price:102, quantity:1},
    {side:'SELL', timeMs:3000, price:102, quantity:2},
    {side:'BUY', timeMs:3222, price:102.02, quantity:3},
    {side:'BUY', timeMs:3400, price:102.06, quantity:4},
  ];
  let selected = 1;
  for (const next of [0, 2, 3, 0]) {
    const marks = layoutReviewMarks(trades, selected, timeX, priceY);
    assert.equal(marks.length, 2);
    const cluster = marks.find(mark => mark.count === 3);
    assert.equal(cluster.next, next);
    const active = marks.at(-1);
    assert.equal(active.index, selected);
    checkTip(active, trades[selected]);
    selected = next;
  }
});

test('zooming apart a cluster restores separate arrows without changing the selection', () => {
  const trades = [
    {side:'SELL', timeMs:1000, price:101, quantity:10},
    {side:'SELL', timeMs:5000, price:101, quantity:10},
  ];
  assert.equal(layoutReviewMarks(trades, 1, timeX, priceY).length, 1);
  const wide = layoutReviewMarks(trades, 1, stamp => timeX(stamp) * 2, priceY);
  assert.equal(wide.length, 2);
  assert.equal(wide.at(-1).index, 1);
  assert.equal(wide.at(-1).points[0][0], timeX(5000) * 2);
});

test('empty and fully coincident orders retain the correct count and wraparound', () => {
  assert.equal(layoutReviewMarks([], -1, timeX, priceY).length, 0);
  const trades = Array.from({length:5000}, () => ({side:'SELL', timeMs:3000, price:100, quantity:1}));
  const marks = layoutReviewMarks(trades, trades.length - 1, timeX, priceY);
  assert.equal(marks.length, 1);
  assert.equal(marks[0].count, trades.length);
  assert.equal(marks[0].index, trades.length - 1);
  assert.equal(marks[0].next, 0);
  checkTip(marks[0], trades.at(-1));
});

test('time lookup clamps at either edge and keeps a selected trade at an identical timestamp', () => {
  const nearestReviewTrade = runInNewContext(source + '\nnearestReviewTrade');
  const trades = [100, 200, 200, 300].map(timeMs => ({timeMs}));
  assert.equal(nearestReviewTrade([], 150, -1), -1);
  assert.equal(nearestReviewTrade(trades, 0, 1), 0);
  assert.equal(nearestReviewTrade(trades, 150, 1), 0);
  assert.equal(nearestReviewTrade(trades, 199, 2), 2);
  assert.equal(nearestReviewTrade(trades, 201, 1), 1);
  assert.equal(nearestReviewTrade(trades, 199, 0), nearestReviewTrade(trades, 201, 0));
  assert.equal(nearestReviewTrade(trades, 400, 1), 3);
});

test('position lookup includes every fill at the hovered instant and no future fills', () => {
  const afterReviewTime = runInNewContext(source + '\nafterReviewTime');
  const steps = [100, 200, 200, 300].map(timeMs => ({timeMs}));
  assert.equal(afterReviewTime([], 100), 0);
  assert.equal(afterReviewTime(steps, 99), 0);
  assert.equal(afterReviewTime(steps, 199), 1);
  assert.equal(afterReviewTime(steps, 200), 3);
  assert.equal(afterReviewTime(steps, 300), 4);
});
