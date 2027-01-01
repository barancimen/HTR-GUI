// Words for versions and dates.

export function shortDate(iso) {
  const date = new Date(iso);
  if (!iso || Number.isNaN(date.getTime())) return iso || '';
  const day = date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  const time = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  return `${day} ${time}`;
}

export function versionLabel(version) {
  const parts = [`Version ${version.number}`, version.source, shortDate(version.created_at)];
  if (version.is_current) parts.push('current');
  if (version.edited) parts.push('edited');
  return parts.join(', ');
}

export const pageLabel = (name, number) => `${name}, page ${number}`;
