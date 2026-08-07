/** A service-worker restart invalidates every preview and approval kept by the side panel. */
export function assertCurrentWorkerEpoch(provided: string, current: string): void {
  if (provided !== current) throw new Error("extension_restarted_repreview_required");
}
