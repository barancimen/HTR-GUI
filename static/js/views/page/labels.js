// Words for versions and pages.

import { shortDate } from '../../dom.js';

export function versionLabel(version) {
  const parts = [`Version ${version.number}`, version.source, shortDate(version.created_at)];
  if (version.is_current) parts.push('current');
  if (version.edited) parts.push('edited');
  return parts.join(', ');
}

export const pageLabel = (name, number) => `${name}, page ${number}`;
