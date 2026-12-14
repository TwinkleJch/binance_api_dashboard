'use strict';

(function (root) {
  const ratioFormat = new Intl.NumberFormat('en-US', {
    maximumFractionDigits: 2,
    minimumFractionDigits: 2,
  });

  function formatMarginRatio(ratio, buffer = null) {
    const rounded = ratioFormat.format(ratio);
    if (rounded !== '100.00') return rounded;
    if (buffer === null) return ratio === 100 ? rounded : (ratio < 100 ? '<' : '>') + '100.00';
    if (buffer === 0) return rounded;
    return (buffer > 0 ? '<' : '>') + '100.00';
  }

  root.formatMarginRatio = formatMarginRatio;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {formatMarginRatio};
  }
})(globalThis);
