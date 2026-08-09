import {
  assertApprovedPreviewResponse,
  assertFillAction,
  assertPreviewResponse,
  DEFAULT_JOBIFY_ORIGIN,
  EXTENSION_VERSION,
  MAPPING_CONTRACT_VERSION,
  PROTOCOL_VERSION,
  type ApplicationTarget,
  type ApprovedPreviewResponse,
  type DocumentKind,
  type DocumentPayload,
  type FillAction,
  type FillResult,
  type FormInventory,
  type PairingState,
  type PreviewResponse,
} from "../core/protocol";
import { parseApplicationTarget } from "../urls/application_target";
import { isValidPairingCode, LOOPBACK_PERMISSION, validateLoopbackOrigin } from "../core/pairing";
import { planFingerprint as calculatePlanFingerprint } from "../core/fingerprint";
import { toWireInventory, toWireTarget } from "../core/wire";
import { assertCurrentWorkerEpoch } from "../core/worker_epoch";

const STORAGE_KEY = "jobify_pairing_v1";
const INSTALLATION_KEY = "jobify_installation_id_v1";
const MAX_JSON_RESPONSE = 2 * 1024 * 1024;
const MAX_DOCUMENT_SIZE = 10 * 1024 * 1024;
const usedFillCapabilities = new Set<string>();
const workerEpoch = crypto.randomUUID();
let installationIdPromise: Promise<string> | null = null;

interface StoredPairing {
  origin: string;
  installationId: string;
  pairingId: string;
  accessToken: string;
}

type WorkerMessage =
  | { type: "GET_PAIRING_STATE" }
  | { type: "GET_SESSION" }
  | { type: "PAIR"; origin: string; code: string }
  | { type: "FORGET_PAIRING" }
  | { type: "GET_ACTIVE_TARGET" }
  | { type: "CAPTURE_PREVIEW"; tabId: number; target: ApplicationTarget }
  | {
      type: "APPROVE_PREVIEW";
      workerEpoch: string;
      previewId: string;
      formFingerprint: string;
      planFingerprint: string;
      selectedActionIds: string[];
      sensitiveActionIds: string[];
      previewActions: FillAction[];
      idempotencyKey: string;
    }
  | {
      type: "APPLY_PREVIEW";
      workerEpoch: string;
      tabId: number;
      target: ApplicationTarget;
      sessionSalt: string;
      approval: ApprovedPreviewResponse;
      sensitiveActionIds: string[];
    }
  | {
      type: "REPORT_RESULT";
      approval: ApprovedPreviewResponse;
      result: FillResult;
      idempotencyKey: string;
    }
  | {
      type: "UNDO";
      tabId: number;
      previewId: string;
      approvalId: string;
      idempotencyKey: string;
    }
  | { type: "DETECT_SUCCESS"; tabId: number; target: ApplicationTarget }
  | {
      type: "CONFIRM_APPLIED";
      jobId: number;
      previewId: string;
      approvalId: string;
      idempotencyKey: string;
    };

if (typeof chrome !== "undefined" && chrome.runtime?.onMessage) initializeWorkerRuntime();

function initializeWorkerRuntime(): void {
  void initializeTrustedStorage();
  chrome.runtime.onInstalled.addListener(() => { void initializeTrustedStorage(); });
  chrome.runtime.onStartup.addListener(() => { void initializeTrustedStorage(); });
  // Open from the explicit action callback instead of automatic panel behavior.
  // Chromium grants activeTab for action.onClicked, which
  // keeps ATS access temporary and scoped to the tab the user chose.
  void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: false }).catch(
    () => undefined,
  );
  chrome.action.onClicked.addListener((tab) => {
    if (tab.id) void chrome.sidePanel.open({ tabId: tab.id }).catch(() => undefined);
  });
  chrome.commands.onCommand.addListener((command) => {
    if (command !== "open-reviewed-autofill") return;
    void openSidePanelForActiveTab();
  });

  chrome.runtime.onMessage.addListener((message: unknown, sender, sendResponse) => {
    const extensionRoot = chrome.runtime.getURL("");
    if (
      sender.id !== chrome.runtime.id || sender.tab !== undefined ||
      typeof sender.url !== "string" || !sender.url.startsWith(extensionRoot) ||
      !isWorkerMessage(message)
    ) {
      sendResponse({ ok: false, error: "invalid_extension_message" });
      return false;
    }
    void handleMessage(message).then(
      (value) => sendResponse({ ok: true, value }),
      (error) => sendResponse({ ok: false, error: safeError(error) }),
    );
    return true;
  });
}

async function handleMessage(message: WorkerMessage): Promise<unknown> {
  switch (message.type) {
    case "GET_PAIRING_STATE":
      return pairingState();
    case "GET_SESSION":
      // Chromium may omit Origin on extension GET fetches. Authenticated bridge
      // calls remain exact-origin protected, so use POST instead of weakening
      // the server's origin requirement.
      return bridgeJson("/session", { method: "POST" });
    case "PAIR":
      return exchangePairing(message.origin, message.code);
    case "FORGET_PAIRING":
      await forgetPairing();
      return pairingState();
    case "GET_ACTIVE_TARGET":
      return activeTarget();
    case "CAPTURE_PREVIEW":
      return capturePreview(message);
    case "APPROVE_PREVIEW":
      return approvePreview(message);
    case "APPLY_PREVIEW":
      return applyPreview(message);
    case "REPORT_RESULT":
      return reportResult(message);
    case "UNDO":
      return undoAndReport(message);
    case "DETECT_SUCCESS":
      return contentMessage(message.tabId, { type: "JOBIFY_SUCCESS_SIGNAL", target: message.target });
    case "CONFIRM_APPLIED":
      return confirmApplied(message);
  }
}

async function initializeTrustedStorage(): Promise<void> {
  await chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
  await installationId();
}

async function openSidePanelForActiveTab(): Promise<void> {
  const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const tab = tabs.length === 1 ? tabs[0] : undefined;
  if (tab?.id) await chrome.sidePanel.open({ tabId: tab.id });
}

export function installationId(): Promise<string> {
  if (installationIdPromise === null) {
    const pending = loadOrCreateInstallationId();
    installationIdPromise = pending;
    // A transient storage failure must be retryable, while every concurrent
    // caller in this worker epoch still shares the same initialization.
    void pending.catch(() => {
      if (installationIdPromise === pending) installationIdPromise = null;
    });
  }
  return installationIdPromise;
}

async function loadOrCreateInstallationId(): Promise<string> {
  const stored = await chrome.storage.local.get(INSTALLATION_KEY);
  const existing = stored[INSTALLATION_KEY];
  if (typeof existing === "string" && /^[0-9a-f-]{36}$/.test(existing)) return existing;
  const created = crypto.randomUUID();
  await chrome.storage.local.set({ [INSTALLATION_KEY]: created });
  return created;
}

async function pairingState(): Promise<PairingState> {
  const pairing = await storedPairing(false);
  return {
    paired: Boolean(pairing),
    origin: pairing?.origin ?? DEFAULT_JOBIFY_ORIGIN,
    installationId: await installationId(),
    pairingId: pairing?.pairingId ?? null,
    extensionVersion: EXTENSION_VERSION,
  };
}

async function exchangePairing(rawOrigin: string, rawCode: string): Promise<PairingState> {
  const origin = validateLoopbackOrigin(rawOrigin);
  const code = rawCode.trim();
  if (!isValidPairingCode(code)) {
    throw new Error("invalid_pairing_code");
  }
  const alreadyGranted = await chrome.permissions.contains({ origins: [LOOPBACK_PERMISSION] });
  if (!alreadyGranted && !await chrome.permissions.request({ origins: [LOOPBACK_PERMISSION] })) {
    throw new Error("localhost_permission_denied");
  }
  let body: unknown;
  try {
    body = await requestJson(origin, "/pairings/exchange", {
      method: "POST",
      body: {
        code,
        installation_id: await installationId(),
        extension_version: EXTENSION_VERSION,
        protocol_version: PROTOCOL_VERSION,
      },
    });
  } catch (error) {
    if (!alreadyGranted) await chrome.permissions.remove({ origins: [LOOPBACK_PERMISSION] });
    throw error;
  }
  if (!isRecord(body)) throw new Error("invalid_pairing_response");
  const pairingId = requiredString(body.pairing_id, "pairing_id", 128);
  const accessToken = requiredString(body.access_token, "access_token", 512);
  if (body.protocol_version !== PROTOCOL_VERSION) throw new Error("protocol_version_mismatch");
  if (validateLoopbackOrigin(requiredString(body.origin, "origin", 128)) !== origin) {
    throw new Error("pairing_origin_mismatch");
  }
  const pairing: StoredPairing = {
    origin,
    installationId: await installationId(),
    pairingId,
    accessToken,
  };
  await chrome.storage.local.set({ [STORAGE_KEY]: pairing });
  return pairingState();
}

async function activeTarget(): Promise<{ tabId: number; target: ApplicationTarget }> {
  const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const tab = tabs.length === 1 ? tabs[0] : undefined;
  if (!tab?.id || !tab.url) throw new Error("active_tab_unavailable");
  const target = parseApplicationTarget(tab.url);
  if (!target) throw new Error("unsupported_application_url");
  return { tabId: tab.id, target };
}

async function capturePreview(message: Extract<WorkerMessage, { type: "CAPTURE_PREVIEW" }>): Promise<{
  sessionSalt: string;
  workerEpoch: string;
  preview: PreviewResponse;
}> {
  await assertTabAndTarget(message.tabId, message.target);
  const sessionSalt = randomHex(32);
  const inventory = await contentMessage(message.tabId, {
    type: "JOBIFY_INVENTORY",
    target: message.target,
    sessionSalt,
  });
  if (!isRecord(inventory) || inventory.target === undefined || !Array.isArray(inventory.fields)) {
    throw new Error("invalid_content_inventory");
  }
  const typedInventory = inventory as unknown as FormInventory;
  const body = await bridgeJson("/previews", {
    method: "POST",
    idempotencyKey: crypto.randomUUID(),
    body: {
      target: toWireTarget(message.target),
      adapter: typedInventory.adapter,
      form_fingerprint: typedInventory.formFingerprint,
      captured_at: typedInventory.capturedAt,
      inventory: toWireInventory(typedInventory),
    },
  });
  const preview = fromWirePreview(body);
  assertPreviewResponse(preview);
  if (preview.formFingerprint !== typedInventory.formFingerprint) throw new Error("preview_fingerprint_mismatch");
  const expectedPlanFingerprint = await calculatePlanFingerprint({
    formFingerprint: preview.formFingerprint,
    profileRevisionId: preview.profileRevisionId,
    applicationCountry: preview.applicationCountry,
    mappingContractVersion: preview.mappingContractVersion,
    documentHashes: preview.actions
      .filter((action): action is Extract<FillAction, { kind: "upload_document" }> => action.kind === "upload_document")
      .map((action) => action.sha256),
    actionIds: preview.actions.map((action) => action.actionId),
  });
  if (preview.planFingerprint !== expectedPlanFingerprint) throw new Error("plan_fingerprint_mismatch");
  return { sessionSalt, workerEpoch, preview };
}

async function approvePreview(
  message: Extract<WorkerMessage, { type: "APPROVE_PREVIEW" }>,
): Promise<ApprovedPreviewResponse> {
  assertOpaqueId(message.previewId, "preview_id");
  assertWorkerEpoch(message.workerEpoch);
  assertIdempotencyKey(message.idempotencyKey);
  message.previewActions.forEach(assertFillAction);
  const selectedIds = boundedIds(message.selectedActionIds);
  const localById = new Map(message.previewActions.map((action) => [action.actionId, action]));
  if (selectedIds.some((actionId) => !localById.has(actionId))) throw new Error("approval_action_not_in_preview");
  const body = await bridgeJson(`/previews/${message.previewId}/approve`, {
    method: "POST",
    idempotencyKey: message.idempotencyKey,
    body: {
      form_fingerprint: message.formFingerprint,
      plan_fingerprint: message.planFingerprint,
      approved_action_ids: selectedIds,
      sensitive_action_ids: boundedIds(message.sensitiveActionIds),
    },
  });
  const approval = fromWireApproval(body, localById, selectedIds);
  assertApprovedPreviewResponse(approval);
  if (
    approval.previewId !== message.previewId ||
    approval.formFingerprint !== message.formFingerprint ||
    approval.planFingerprint !== message.planFingerprint
  ) throw new Error("approval_binding_mismatch");
  return approval;
}

async function applyPreview(
  message: Extract<WorkerMessage, { type: "APPLY_PREVIEW" }>,
): Promise<FillResult> {
  assertWorkerEpoch(message.workerEpoch);
  await assertTabAndTarget(message.tabId, message.target);
  assertApprovedPreviewResponse(message.approval);
  assertUnexpired(message.approval.expiresAt);
  if (usedFillCapabilities.has(message.approval.capability)) throw new Error("fill_capability_already_used");
  usedFillCapabilities.add(message.approval.capability);
  const documents: Partial<Record<DocumentKind, DocumentPayload>> = {};
  for (const action of message.approval.actions) {
    if (action.kind !== "upload_document" || documents[action.documentKind]) continue;
    documents[action.documentKind] = await downloadDocument(message.approval, action);
  }
  const result = await contentMessage(message.tabId, {
    type: "JOBIFY_FILL",
    target: message.target,
    sessionSalt: message.sessionSalt,
    expectedFormFingerprint: message.approval.formFingerprint,
    actions: message.approval.actions,
    sensitiveActionIds: boundedIds(message.sensitiveActionIds),
    documents,
  });
  if (!isFillResult(result)) throw new Error("invalid_fill_result");
  return result;
}

async function downloadDocument(
  approval: ApprovedPreviewResponse,
  action: Extract<FillAction, { kind: "upload_document" }>,
): Promise<DocumentPayload> {
  assertOpaqueId(approval.previewId, "preview_id");
  const pairing = await storedPairing(true);
  return fetchWithTimeout(
    `${pairing.origin}/api/extension/v2/previews/${approval.previewId}/document/${action.documentKind}`,
    {
      // As with the session handshake, POST ensures Chromium includes the
      // extension Origin without broadening the server-side trust boundary.
      method: "POST",
      headers: authHeaders(pairing, { capability: approval.capability }),
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
      referrerPolicy: "no-referrer",
    },
    async (response, abort) => {
      if (!response.ok) {
        if (response.status === 401) {
          await forgetPairing();
          throw new Error("pairing_not_authorized");
        }
        throw new Error("document_download_failed");
      }
      const bytes = await readBoundedResponse(
        response, MAX_DOCUMENT_SIZE, "document_size_invalid", abort,
      );
      if (bytes.length <= 0 || bytes.length !== action.size) {
        throw new Error("document_size_changed");
      }
      return {
        kind: action.documentKind,
        filename: action.filename,
        mimeType: action.mimeType,
        sha256: action.sha256,
        size: action.size,
        base64: bytesToBase64(bytes),
      };
    },
  );
}

async function reportResult(
  message: Extract<WorkerMessage, { type: "REPORT_RESULT" }>,
): Promise<unknown> {
  assertApprovedPreviewResponse(message.approval);
  assertIdempotencyKey(message.idempotencyKey);
  return bridgeJson(`/previews/${message.approval.previewId}/result`, {
    method: "POST",
    idempotencyKey: message.idempotencyKey,
    capability: message.approval.capability,
    body: {
      approval_id: message.approval.approvalId,
      plan_fingerprint: message.approval.planFingerprint,
      status: message.result.status,
      applied_action_ids: message.result.appliedActionIds,
      failed_action_id: message.result.failedActionId,
      reason_code: message.result.reasonCode,
      requires_repreview: message.result.requiresRepreview,
      validation_count: message.result.validation.filter((item) => !item.valid).length,
    },
  });
}

async function undoAndReport(
  message: Extract<WorkerMessage, { type: "UNDO" }>,
): Promise<{ restored: number; failed: number; recorded: boolean }> {
  assertOpaqueId(message.previewId, "preview_id");
  assertOpaqueId(message.approvalId, "approval_id");
  assertIdempotencyKey(message.idempotencyKey);
  const outcome = await contentMessage(message.tabId, { type: "JOBIFY_UNDO" });
  if (!isRecord(outcome) || !Number.isSafeInteger(outcome.restored) || !Number.isSafeInteger(outcome.failed) ||
    Number(outcome.restored) < 0 || Number(outcome.failed) < 0) {
    throw new Error("invalid_undo_result");
  }
  let recorded = true;
  try {
    await bridgeJson(`/previews/${message.previewId}/undo`, {
      method: "POST",
      idempotencyKey: message.idempotencyKey,
      body: {
        approval_id: message.approvalId,
        restored_count: outcome.restored,
        failed_count: outcome.failed,
      },
    });
  } catch {
    recorded = false;
  }
  return { restored: Number(outcome.restored), failed: Number(outcome.failed), recorded };
}

async function confirmApplied(
  message: Extract<WorkerMessage, { type: "CONFIRM_APPLIED" }>,
): Promise<unknown> {
  if (!Number.isSafeInteger(message.jobId) || message.jobId <= 0) throw new Error("invalid_job_id");
  assertIdempotencyKey(message.idempotencyKey);
  assertOpaqueId(message.previewId, "preview_id");
  assertOpaqueId(message.approvalId, "approval_id");
  return bridgeJson("/applications/confirm", {
    method: "POST",
    idempotencyKey: message.idempotencyKey,
    body: {
      job_id: message.jobId,
      preview_id: message.previewId,
      approval_id: message.approvalId,
      confirmed: true,
      idempotency_key: message.idempotencyKey,
    },
  });
}

async function contentMessage(tabId: number, message: object): Promise<unknown> {
  if (!Number.isSafeInteger(tabId) || tabId <= 0) throw new Error("invalid_tab_id");
  await chrome.scripting.executeScript({ target: { tabId }, files: ["content/form_bridge.js"] });
  const response: unknown = await chrome.tabs.sendMessage(tabId, message);
  if (!isRecord(response) || typeof response.ok !== "boolean") throw new Error("invalid_content_response");
  if (!response.ok) throw new Error(safeRemoteCode(response.error));
  return response.value;
}

async function bridgeJson(
  path: string,
  options: { method: "GET" | "POST"; body?: object; idempotencyKey?: string; capability?: string },
): Promise<unknown> {
  const pairing = await storedPairing(true);
  return requestJson(pairing.origin, path, options, pairing);
}

async function requestJson(
  origin: string,
  path: string,
  options: { method: "GET" | "POST"; body?: object; idempotencyKey?: string; capability?: string },
  pairing?: StoredPairing,
): Promise<unknown> {
  if (!/^\/[A-Za-z0-9_/-]+$/.test(path) || path.includes("//") || path.includes("..")) {
    throw new Error("invalid_bridge_path");
  }
  const requestInit: RequestInit = {
    method: options.method,
    headers: pairing
      ? authHeaders(pairing, options)
      : { "Content-Type": "application/json", "X-Jobify-Protocol": String(PROTOCOL_VERSION) },
    credentials: "omit",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "no-referrer",
  };
  if (options.body) requestInit.body = JSON.stringify(options.body);
  return fetchWithTimeout(
    `${origin}/api/extension/v2${path}`,
    requestInit,
    async (response, abort) => {
      if (!response.ok) {
        if (response.status === 401) {
          if (pairing) await forgetPairing();
          throw new Error("pairing_not_authorized");
        }
        if (response.status === 409) throw new Error("bridge_state_conflict");
        if (response.status === 412) throw new Error("stale_preview");
        if (response.status === 426) throw new Error("protocol_version_mismatch");
        if (response.status === 503) throw new Error("bridge_disabled");
        if (response.status === 403) throw new Error("bridge_scope_rejected");
        if (response.status === 404) throw new Error("job_or_preview_not_found");
        if (response.status === 422) throw new Error("bridge_input_rejected");
        throw new Error("bridge_request_failed");
      }
      const bytes = await readBoundedResponse(
        response, MAX_JSON_RESPONSE, "bridge_response_too_large", abort,
      );
      let text: string;
      try {
        text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
      } catch {
        throw new Error("invalid_bridge_response");
      }
      try {
        return JSON.parse(text) as unknown;
      } catch {
        throw new Error("invalid_bridge_response");
      }
    },
  );
}

function authHeaders(
  pairing: StoredPairing,
  options: { idempotencyKey?: string; capability?: string },
): Record<string, string> {
  const headers: Record<string, string> = {
    Authorization: `Bearer ${pairing.accessToken}`,
    "Content-Type": "application/json",
    "X-Jobify-Protocol": String(PROTOCOL_VERSION),
    "X-Jobify-Installation": pairing.installationId,
  };
  if (options.idempotencyKey) headers["Idempotency-Key"] = options.idempotencyKey;
  if (options.capability) headers["X-Jobify-Capability"] = options.capability;
  return headers;
}

export async function fetchWithTimeout<T>(
  url: string,
  init: RequestInit,
  consume: (response: Response, abort: () => void) => Promise<T>,
  timeoutMs = 10_000,
): Promise<T> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    let response: Response;
    try {
      response = await fetch(url, { ...init, signal: controller.signal });
    } catch {
      throw new Error("bridge_unreachable");
    }
    return await consume(response, () => controller.abort());
  } finally {
    clearTimeout(timeout);
  }
}

export async function readBoundedResponse(
  response: Response,
  maximumBytes: number,
  tooLargeCode: "bridge_response_too_large" | "document_size_invalid",
  abort: () => void,
): Promise<Uint8Array> {
  const declaredHeader = response.headers.get("content-length");
  if (declaredHeader !== null) {
    if (!/^\d+$/.test(declaredHeader)) throw new Error(tooLargeCode);
    const declared = Number(declaredHeader);
    if (!Number.isSafeInteger(declared) || declared > maximumBytes) {
      abort();
      throw new Error(tooLargeCode);
    }
  }
  if (!response.body) return new Uint8Array();
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  while (true) {
    let item: ReadableStreamReadResult<Uint8Array>;
    try {
      item = await reader.read();
    } catch {
      throw new Error("bridge_unreachable");
    }
    if (item.done) break;
    total += item.value.byteLength;
    if (total > maximumBytes) {
      abort();
      void reader.cancel().catch(() => undefined);
      throw new Error(tooLargeCode);
    }
    chunks.push(item.value);
  }
  const combined = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return combined;
}

async function storedPairing(required: true): Promise<StoredPairing>;
async function storedPairing(required: false): Promise<StoredPairing | null>;
async function storedPairing(required: boolean): Promise<StoredPairing | null> {
  const stored = await chrome.storage.local.get(STORAGE_KEY);
  const candidate = stored[STORAGE_KEY];
  if (!isRecord(candidate)) {
    if (required) throw new Error("extension_not_paired");
    return null;
  }
  const origin = validateLoopbackOrigin(candidate.origin);
  const installation = requiredString(candidate.installationId, "installation_id", 64);
  const pairingId = requiredString(candidate.pairingId, "pairing_id", 128);
  const token = requiredString(candidate.accessToken, "access_token", 512);
  return { origin, installationId: installation, pairingId, accessToken: token };
}

async function assertTabAndTarget(tabId: number, target: ApplicationTarget): Promise<void> {
  if (!Number.isSafeInteger(tabId) || tabId <= 0 || !target) {
    throw new Error("invalid_application_target");
  }
  const supplied = parseApplicationTarget(target.canonicalUrl);
  const tab = await chrome.tabs.get(tabId);
  const current = typeof tab.url === "string" ? parseApplicationTarget(tab.url) : null;
  for (const candidate of [supplied, current]) {
    if (!candidate || candidate.platform !== target.platform ||
      candidate.sourceScope !== target.sourceScope || candidate.sourceJobId !== target.sourceJobId ||
      candidate.canonicalUrl !== target.canonicalUrl) {
      throw new Error("application_target_changed");
    }
  }
}

async function forgetPairing(): Promise<void> {
  await chrome.storage.local.remove(STORAGE_KEY);
  await chrome.permissions.remove({ origins: [LOOPBACK_PERMISSION] });
}

function fromWirePreview(value: unknown): PreviewResponse {
  if (!isRecord(value)) throw new Error("invalid_preview_response");
  const job = isRecord(value.job) ? value.job : {};
  const actions = Array.isArray(value.actions) ? value.actions.map(fromWireAction) : [];
  const unresolved = Array.isArray(value.unresolved) ? value.unresolved.map((raw) => {
    if (!isRecord(raw)) throw new Error("invalid_unresolved_field");
    if (!["missing", "sensitive", "unsupported"].includes(String(raw.classification))) {
      throw new Error("invalid_unresolved_classification");
    }
    return {
      fieldId: requiredString(raw.field_id, "field_id", 128),
      label: typeof raw.label === "string" ? raw.label.slice(0, 500) : "",
      classification: raw.classification as "missing" | "sensitive" | "unsupported",
      reasonCode: requiredString(raw.reason_code, "reason_code", 128),
    };
  }) : [];
  const jobId = Number(job.id);
  if (!Number.isSafeInteger(jobId) || jobId <= 0) throw new Error("invalid_job_id");
  if (job.source_state !== "open" && job.source_state !== "closed_at_source") {
    throw new Error("invalid_job_source_state");
  }
  return {
    previewId: requiredString(value.preview_id, "preview_id", 128),
    expiresAt: requiredString(value.expires_at, "expires_at", 64),
    formFingerprint: requiredString(value.form_fingerprint, "form_fingerprint", 128),
    planFingerprint: requiredString(value.plan_fingerprint, "plan_fingerprint", 128),
    profileRevisionId: requiredString(value.profile_revision_id, "profile_revision_id", 128),
    applicationCountry: value.application_country === null
      ? null
      : requiredString(value.application_country, "application_country", 2),
    mappingContractVersion: requiredInteger(
      value.mapping_contract_version,
      "mapping_contract_version",
      MAPPING_CONTRACT_VERSION,
      MAPPING_CONTRACT_VERSION,
    ),
    job: {
      id: jobId,
      title: requiredString(job.title, "job_title", 500),
      company: requiredString(job.company, "company", 500),
      sourceState: job.source_state,
    },
    actions,
    unresolved,
  };
}

function fromWireApproval(
  value: unknown,
  localById: Map<string, FillAction>,
  selectedIds: string[],
): ApprovedPreviewResponse {
  if (!isRecord(value) || !Array.isArray(value.approved_action_ids)) throw new Error("invalid_approval_response");
  const approvedIds = boundedIds(value.approved_action_ids as string[]);
  const approvedSet = new Set(approvedIds);
  if (approvedIds.length !== selectedIds.length || selectedIds.some((id) => !approvedSet.has(id))) {
    throw new Error("approval_action_set_mismatch");
  }
  return {
    previewId: requiredString(value.preview_id, "preview_id", 128),
    approvalId: requiredString(value.approval_id, "approval_id", 128),
    capability: requiredString(value.capability, "capability", 512),
    expiresAt: requiredString(value.expires_at, "expires_at", 64),
    formFingerprint: requiredString(value.form_fingerprint, "form_fingerprint", 128),
    planFingerprint: requiredString(value.plan_fingerprint, "plan_fingerprint", 128),
    actions: selectedIds.map((id) => localById.get(id)!),
  };
}

function fromWireAction(raw: unknown): FillAction {
  if (!isRecord(raw)) throw new Error("invalid_fill_action");
  const common = {
    actionId: requiredString(raw.action_id, "action_id", 128),
    kind: requiredString(raw.kind, "action_kind", 64),
    classification: requiredString(raw.classification, "classification", 32),
    displayLabel: requiredString(raw.display_label, "display_label", 500),
  };
  let action: unknown;
  if (common.kind === "add_employment_section" || common.kind === "add_education_section") {
    assertExactKeys(raw, ["action_id", "kind", "classification", "display_label", "control_id"]);
    action = { ...common, controlId: requiredString(raw.control_id, "control_id", 128) };
  } else {
    const field = {
      ...common,
      fieldId: requiredString(raw.field_id, "field_id", 128),
      semanticKey: requiredString(raw.semantic_key, "semantic_key", 256),
      expectedValueDigest: requiredString(raw.expected_value_digest, "expected_value_digest", 128),
    };
    if (common.kind === "set_text") {
      assertExactKeys(raw, [
        "action_id", "kind", "classification", "display_label", "field_id",
        "semantic_key", "expected_value_digest", "value",
      ]);
      if (typeof raw.value !== "string") throw new Error("invalid_text_action_value");
      action = { ...field, value: raw.value };
    }
    else if (common.kind === "set_select") {
      assertExactKeys(raw, [
        "action_id", "kind", "classification", "display_label", "field_id", "semantic_key",
        "expected_value_digest", "option_value_hash", "option_display_label", "expected_option_digest",
      ]);
      action = {
        ...field,
        optionValueHash: requiredString(raw.option_value_hash, "option_value_hash", 128),
        optionDisplayLabel: requiredString(raw.option_display_label, "option_display_label", 500),
        expectedOptionDigest: requiredString(raw.expected_option_digest, "expected_option_digest", 128),
      };
    }
    else if (common.kind === "set_checked") {
      assertExactKeys(raw, [
        "action_id", "kind", "classification", "display_label", "field_id",
        "semantic_key", "expected_value_digest", "checked",
      ]);
      if (typeof raw.checked !== "boolean") throw new Error("invalid_checked_action_value");
      action = { ...field, checked: raw.checked };
    }
    else if (common.kind === "upload_document") {
      assertExactKeys(raw, [
        "action_id", "kind", "classification", "display_label", "field_id", "semantic_key",
        "expected_value_digest", "document_kind", "filename", "mime_type", "sha256", "size",
      ]);
      action = {
        ...field,
        documentKind: raw.document_kind,
        filename: requiredString(raw.filename, "filename", 180),
        mimeType: raw.mime_type,
        sha256: requiredString(raw.sha256, "document_hash", 128),
        size: Number(raw.size),
      };
    }
    else throw new Error("unsupported_fill_action");
  }
  assertFillAction(action);
  return action;
}

function assertExactKeys(value: Record<string, unknown>, allowed: string[]): void {
  const allowedSet = new Set(allowed);
  if (Object.keys(value).length !== allowed.length || Object.keys(value).some((key) => !allowedSet.has(key))) {
    throw new Error("unexpected_fill_action_key");
  }
}

function boundedIds(value: string[]): string[] {
  if (!Array.isArray(value) || value.length > 300) throw new Error("action_id_limit_exceeded");
  const result = value.map((item) => requiredString(item, "action_id", 128));
  if (new Set(result).size !== result.length) throw new Error("duplicate_action_id");
  return result;
}

function assertOpaqueId(value: string, label: string): void {
  if (!/^[A-Za-z0-9_-]{1,128}$/.test(value)) throw new Error(`invalid_${label}`);
}

function assertIdempotencyKey(value: string): void {
  if (!/^[A-Za-z0-9._:-]{8,128}$/.test(value)) throw new Error("invalid_idempotency_key");
}

function assertWorkerEpoch(value: string): void {
  assertCurrentWorkerEpoch(value, workerEpoch);
}

function isWorkerMessage(value: unknown): value is WorkerMessage {
  if (!isRecord(value) || typeof value.type !== "string") return false;
  return [
    "GET_PAIRING_STATE", "GET_SESSION", "PAIR", "FORGET_PAIRING", "GET_ACTIVE_TARGET",
    "CAPTURE_PREVIEW", "APPROVE_PREVIEW", "APPLY_PREVIEW", "REPORT_RESULT", "UNDO",
    "DETECT_SUCCESS", "CONFIRM_APPLIED",
  ].includes(value.type);
}

function isFillResult(value: unknown): value is FillResult {
  return isRecord(value) && ["filled", "partial", "stale", "manual_fallback"].includes(String(value.status)) &&
    Array.isArray(value.appliedActionIds) && Array.isArray(value.validation);
}

function assertUnexpired(value: string): void {
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp) || timestamp <= Date.now()) throw new Error("fill_capability_expired");
}

function requiredString(value: unknown, label: string, max: number): string {
  if (typeof value !== "string" || value.length < 1 || value.length > max) throw new Error(`invalid_${label}`);
  return value;
}

function requiredInteger(value: unknown, label: string, minimum: number, maximum: number): number {
  if (!Number.isSafeInteger(value) || Number(value) < minimum || Number(value) > maximum) {
    throw new Error(`invalid_${label}`);
  }
  return Number(value);
}

function randomHex(bytes: number): string {
  const value = crypto.getRandomValues(new Uint8Array(bytes));
  return [...value].map((item) => item.toString(16).padStart(2, "0")).join("");
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...bytes.subarray(index, Math.min(index + chunk, bytes.length)));
  }
  return btoa(binary);
}

function safeRemoteCode(value: unknown): string {
  return typeof value === "string" && /^[a-z0-9_]{1,80}$/.test(value) ? value : "content_bridge_failed";
}

function safeError(value: unknown): string {
  if (!(value instanceof Error)) return "extension_operation_failed";
  return /^[a-z0-9_]{1,80}$/.test(value.message) ? value.message : "extension_operation_failed";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
