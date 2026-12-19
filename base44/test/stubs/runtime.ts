// Test stand-in for Base44's `base44:runtime` secrets module.
export const testSecrets: Record<string, string> = {};
export const secrets = { get: (k: string): string | undefined => testSecrets[k] };
