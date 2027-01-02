// Makes every dropdown wide enough for its longest entry, so that it keeps its
// width when another entry is chosen. The open list takes its width from the
// box in app.css. The length is given in em, so it follows the size of the text.

const canvas = document.createElement('canvas').getContext('2d');

function measure(select) {
  const style = getComputedStyle(select);
  // The chosen entry is bold in the open list.
  canvas.font = `bold ${style.fontSize} ${style.fontFamily}`;
  const longest = Math.max(0, ...[...select.options].map((option) => canvas.measureText(option.label).width));
  select.style.setProperty('--longest', `${(longest / parseFloat(style.fontSize)).toFixed(2)}em`);
}

export function keepSelectWidths(root) {
  new MutationObserver((changes) => {
    const selects = new Set();
    for (const { target, addedNodes } of changes) {
      const around = target.closest('select');
      if (around) selects.add(around);
      for (const node of addedNodes) {
        if (node.nodeType !== Node.ELEMENT_NODE) continue;
        if (node.matches('select')) selects.add(node);
        for (const select of node.querySelectorAll('select')) selects.add(select);
      }
    }
    for (const select of selects) if (select.isConnected) measure(select);
  }).observe(root, { childList: true, subtree: true });
}
