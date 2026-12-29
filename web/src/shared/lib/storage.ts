export function recall(key: string): string | null {
  try {
    return localStorage.getItem(`safebasket.${key}`);
  } catch {
    return null;
  }
}

export function remember(key: string, value: string): void {
  try {
    localStorage.setItem(`safebasket.${key}`, value);
  } catch {
    return;
  }
}
