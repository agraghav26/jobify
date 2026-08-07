import type { ApplicationTarget } from "../core/protocol";

const BOARD_ID = /^[a-z0-9][a-z0-9_-]{0,99}$/;
const GREENHOUSE_JOB_ID = /^[1-9][0-9]{0,29}$/;
const LEVER_JOB_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

/** Parse only direct official application pages. Query/fragment variants fail closed. */
export function parseApplicationTarget(rawUrl: string): ApplicationTarget | null {
  let url: URL;
  try {
    url = new URL(rawUrl);
  } catch {
    return null;
  }
  if (
    url.protocol !== "https:" || url.username || url.password || url.port ||
    url.search || url.hash || url.pathname.includes("//") || url.pathname.endsWith("/")
  ) return null;

  const host = url.hostname.toLowerCase();
  if (url.hostname !== host || host.endsWith(".")) return null;
  const parts = url.pathname.split("/").filter(Boolean);

  if (
    (host === "boards.greenhouse.io" || host === "job-boards.greenhouse.io") &&
    parts.length === 3 && parts[1] === "jobs" && BOARD_ID.test(parts[0] ?? "") &&
    GREENHOUSE_JOB_ID.test(parts[2] ?? "")
  ) {
    return {
      platform: "greenhouse",
      sourceScope: parts[0]!,
      sourceJobId: parts[2]!,
      canonicalUrl: `https://${host}/${parts[0]}/jobs/${parts[2]}`,
    };
  }

  if (
    host === "jobs.lever.co" && (parts.length === 2 || parts.length === 3) &&
    (parts.length === 2 || parts[2] === "apply") && BOARD_ID.test(parts[0] ?? "") &&
    LEVER_JOB_ID.test(parts[1] ?? "")
  ) {
    return {
      platform: "lever",
      sourceScope: parts[0]!,
      sourceJobId: parts[1]!,
      canonicalUrl: `https://${host}/${parts[0]}/${parts[1]}${parts.length === 3 ? "/apply" : ""}`,
    };
  }
  return null;
}
