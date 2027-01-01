// Calculations for the examples view that do not touch the page.

const collator = new Intl.Collator(undefined, { numeric: true });

export const styleLabel = (style) => style || 'No style';

export function countPages(count) {
  return `${count} ${count === 1 ? 'page' : 'pages'}`;
}

// One row per style, in the same form as `styles` in the overview. It is
// worked out here so that the numbers follow a change to one page without
// loading every page again.
export function summarizeStyles(pages) {
  const styles = new Map();
  for (const page of pages) {
    let row = styles.get(page.style);
    if (!row) {
      row = { style: page.style, corrected: 0, examples: 0, measured: 0, sum: 0 };
      styles.set(page.style, row);
    }
    row.corrected += 1;
    if (page.is_example) row.examples += 1;
    if (page.model_cer !== null) {
      row.measured += 1;
      row.sum += page.model_cer;
    }
  }
  return [...styles.values()]
    .map(({ sum, ...row }) => ({ ...row, mean_cer: row.measured ? sum / row.measured : null }))
    .sort((a, b) => compareStyles(a.style, b.style));
}

// Pages without a style come last.
function compareStyles(a, b) {
  if (!a || !b) return Number(!a) - Number(!b);
  return collator.compare(a, b);
}

// Styles without a measurement stay at the end in both directions.
export function sortStyles(styles, { key, descending }) {
  const direction = descending ? -1 : 1;
  return [...styles].sort((a, b) => {
    if (key === 'style') return direction * compareStyles(a.style, b.style);
    if (a[key] === null || b[key] === null) return Number(a[key] === null) - Number(b[key] === null);
    return direction * (a[key] - b[key]);
  });
}

// filters.style is null for every style and '' for pages without one.
// `pages` must be in library order, which also decides between equals.
export function choosePages(pages, filters) {
  const chosen = pages.filter((page) => (filters.style === null || page.style === filters.style)
    && (filters.examples === 'all' || page.is_example === (filters.examples === 'only')));
  if (filters.sort === 'error') {
    chosen.sort((a, b) => (b.model_cer ?? -1) - (a.model_cer ?? -1));
  } else if (filters.sort === 'style') {
    chosen.sort((a, b) => compareStyles(a.style, b.style));
  }
  return chosen;
}
