/** A missing key is null. An exception gives no evidence about the previous value. */
export function readRecovery<T>(read: () => T): T | undefined {
  try {
    return read();
  } catch {
    try { return read(); } catch { return undefined; }
  }
}

export function readTabValue(key: string) {
  return readRecovery(() => window.sessionStorage.getItem(key));
}

/** A storage implementation may ignore a mutation or throw after applying it. */
export function writeTabValue(key: string, value: string | null): boolean | undefined {
  try {
    if (value === null) window.sessionStorage.removeItem(key);
    else window.sessionStorage.setItem(key, value);
  } catch {
    // The value in the slot determines whether this change needs another attempt.
  }
  const actual = readTabValue(key);
  return actual === undefined ? undefined : actual === value;
}
