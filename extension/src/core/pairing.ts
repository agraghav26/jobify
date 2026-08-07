export const LOOPBACK_PERMISSION = "http://127.0.0.1/*";

const PAIRING_CODE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.[A-Za-z0-9_-]{16,48}$/;

export function isValidPairingCode(value: string): boolean {
  return PAIRING_CODE.test(value);
}

export function validateLoopbackOrigin(value: unknown): string {
  if (typeof value !== "string") throw new Error("invalid_jobify_origin");
  let url: URL;
  try { url = new URL(value); } catch { throw new Error("invalid_jobify_origin"); }
  if (
    url.protocol !== "http:" || url.hostname !== "127.0.0.1" || !url.port ||
    url.username || url.password || url.pathname !== "/" || url.search || url.hash
  ) throw new Error("invalid_jobify_origin");
  const port = Number(url.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error("invalid_jobify_origin");
  return url.origin;
}
