// Values remembered in this browser. Nothing breaks when storage is blocked.

export function recall(key) {
  try { return localStorage.getItem(key); } catch (error) { return null; }
}

export function remember(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch (error) { /* storage is full or blocked */ }
}
