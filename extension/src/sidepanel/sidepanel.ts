import type {
  ApplicationTarget,
  ApprovedPreviewResponse,
  FillAction,
  FillResult,
  PairingState,
  PreviewResponse,
} from "../core/protocol";
import {
  actionPreviewValue,
  affectedActionLabels,
  isStructuralAction,
  normalizeApprovedActionIds,
} from "../core/action_selection";

interface ActiveContext { tabId: number; target: ApplicationTarget }
interface CapturedPreview { sessionSalt: string; workerEpoch: string; preview: PreviewResponse }
interface ApprovalAttempt {
  previewId: string;
  idempotencyKey: string;
  selectedActionIds: string[];
  sensitiveActionIds: string[];
}

const state: {
  active: ActiveContext | null;
  captured: CapturedPreview | null;
  approval: ApprovedPreviewResponse | null;
  approvalAttempt: ApprovalAttempt | null;
  selectedSensitive: string[];
  fillResult: FillResult | null;
  resultIdempotencyKey: string | null;
  resultReported: boolean;
  resultReportClosed: boolean;
  resultReportPromise: Promise<void> | null;
} = {
  active: null, captured: null, approval: null, approvalAttempt: null,
  selectedSensitive: [], fillResult: null,
  resultIdempotencyKey: null, resultReported: false, resultReportClosed: false,
  resultReportPromise: null,
};

const statusCard = byId("status-card");
const connectionStatus = byId("connection-status");
const pairingCard = byId("pairing-card");
const targetCard = byId("target-card");
const targetStatus = byId("target-status");
const previewCard = byId("preview-card");
const fillCard = byId("fill-card");
const resultCard = byId("result-card");
const loopbackPermission = "http://127.0.0.1/*";
const activeTargetRetryDelaysMs = [100, 250, 500] as const;

byId("pairing-form").addEventListener("submit", (event) => { void pair(event); });
byId("forget-button").addEventListener("click", () => { void forgetPairing(); });
byId("preview-button").addEventListener("click", () => { void buildPreview(); });
byId("refresh-target-button").addEventListener("click", () => { void refreshTarget(true); });
byId("approval-form").addEventListener("submit", (event) => { void approve(event); });
byId("fill-button").addEventListener("click", () => { void fill(); });
byId("undo-button").addEventListener("click", () => { void undo(); });
byId("repreview-button").addEventListener("click", () => { void buildPreview(); });
byId("submitted-confirmation").addEventListener("change", (event) => {
  byButton("mark-applied-button").disabled = !(event.target as HTMLInputElement).checked;
});
byId("closed-source-confirmation").addEventListener("change", enforceStructuralPass);
byId("mark-applied-button").addEventListener("click", () => { void confirmApplied(); });
byId("check-success-button").addEventListener("click", () => { void checkSuccess(); });
byId("retry-result-report-button").addEventListener("click", () => { void reportCurrentResult(); });

void initialize();

async function initialize(): Promise<void> {
  try {
    const pairing = await send<PairingState>({ type: "GET_PAIRING_STATE" });
    if (!pairing.paired) {
      text(connectionStatus, "Not paired. Create a code in the local Jobify dashboard.");
      byInput("jobify-origin").value = pairing.origin;
      pairingCard.hidden = false;
      return;
    }
    const session = await send<Record<string, unknown>>({ type: "GET_SESSION" });
    if (session.bridge_enabled !== true) throw new Error("bridge_disabled");
    text(connectionStatus, "Paired with local Jobify.");
    connectionStatus.className = "success";
    byId("forget-button").hidden = false;
    targetCard.hidden = false;
    if (session.profile_ready !== true) {
      text(targetStatus, "Create and approve an Application Profile in Jobify first.");
      byButton("preview-button").disabled = true;
      return;
    }
    await refreshTarget(true);
  } catch (error) {
    if (isExtensionRestart(error)) renderExtensionRestartRequired();
    else showError(error);
  }
}

async function pair(event: Event): Promise<void> {
  event.preventDefault();
  setBusy(byButtonFromForm(event), true);
  try {
    if (!await chrome.permissions.request({ origins: [loopbackPermission] })) {
      throw new Error("localhost_permission_denied");
    }
    const pairing = await send<PairingState>({
      type: "PAIR",
      origin: byInput("jobify-origin").value,
      code: byInput("pairing-code").value,
    });
    byInput("pairing-code").value = "";
    pairingCard.hidden = true;
    byId("forget-button").hidden = false;
    targetCard.hidden = false;
    text(connectionStatus, pairing.paired ? "Paired with local Jobify." : "Pairing failed.");
    await refreshTarget(true);
  } catch (error) {
    await chrome.permissions.remove({ origins: [loopbackPermission] });
    showError(error);
  } finally {
    setBusy(byButtonFromForm(event), false);
  }
}

async function forgetPairing(): Promise<void> {
  const button = byButton("forget-button");
  setBusy(button, true);
  try {
    await send({ type: "FORGET_PAIRING" });
    resetAfterPreview();
    targetCard.hidden = true;
    pairingCard.hidden = false;
    button.hidden = true;
    connectionStatus.className = "";
    text(connectionStatus, "Forgotten locally. Revoke the installation in Jobify if it is still listed there.");
  } catch (error) {
    showError(error);
  } finally {
    setBusy(button, false);
  }
}

async function refreshTarget(retryTransient = false): Promise<void> {
  const retryButton = byButton("refresh-target-button");
  setBusy(retryButton, true);
  try {
    state.active = await activeContextWithBoundedRetry(retryTransient);
    text(targetStatus, `${titleCase(state.active.target.platform)} · ${state.active.target.sourceScope} · job ${state.active.target.sourceJobId}`);
    targetStatus.className = "";
    retryButton.hidden = true;
    byButton("preview-button").disabled = false;
  } catch (error) {
    state.active = null;
    text(
      targetStatus,
      errorCode(error) === "active_tab_unavailable"
        ? "Jobify temporarily lost access to the application tab after the browser permission prompt. Return to the application tab, then reopen Jobify from its toolbar icon. Your pairing is still saved. If access is already granted, try checking again."
        : humanError(error),
    );
    targetStatus.className = "error";
    byButton("preview-button").disabled = true;
    retryButton.hidden = false;
  } finally {
    setBusy(retryButton, false);
  }
}

async function activeContextWithBoundedRetry(retryTransient: boolean): Promise<ActiveContext> {
  let lastError: unknown = new Error("active_tab_unavailable");
  const delays = retryTransient ? [0, ...activeTargetRetryDelaysMs] : [0];
  for (const delayMs of delays) {
    if (delayMs > 0) await delay(delayMs);
    try {
      return await send<ActiveContext>({ type: "GET_ACTIVE_TARGET" });
    } catch (error) {
      lastError = error;
      if (errorCode(error) !== "active_tab_unavailable") throw error;
    }
  }
  throw lastError;
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => { setTimeout(resolve, milliseconds); });
}

async function buildPreview(): Promise<void> {
  await refreshTarget(true);
  if (!state.active) return;
  setBusy(byButton("preview-button"), true);
  resetAfterPreview();
  try {
    state.captured = await send<CapturedPreview>({
      type: "CAPTURE_PREVIEW",
      tabId: state.active.tabId,
      target: state.active.target,
    });
    renderPreview(state.captured.preview);
    previewCard.hidden = false;
  } catch (error) {
    showError(error);
  } finally {
    setBusy(byButton("preview-button"), false);
  }
}

function renderPreview(preview: PreviewResponse): void {
  const summary = byId("job-summary");
  summary.replaceChildren();
  const heading = document.createElement("strong");
  heading.textContent = preview.job.title;
  const detail = document.createElement("p");
  detail.textContent = preview.job.company;
  summary.append(heading, detail);
  const closed = preview.job.sourceState === "closed_at_source";
  byId("closed-warning").hidden = !closed;
  byInput("closed-source-confirmation").checked = false;

  const actions = byId("action-list");
  actions.replaceChildren();
  for (const action of preview.actions) actions.append(renderAction(action));
  if (preview.actions.length === 0) {
    const empty = document.createElement("p");
    empty.textContent = "No saved fact maps safely to this form.";
    actions.append(empty);
  }

  const unresolved = byId("unresolved-list");
  unresolved.replaceChildren();
  for (const field of preview.unresolved) {
    const row = document.createElement("div");
    row.className = "unresolved";
    row.textContent = `${field.label || "Unlabelled field"} — ${field.classification} (${field.reasonCode})`;
    unresolved.append(row);
  }
  byButton("approve-button").disabled = preview.actions.length === 0;
  enforceStructuralPass();
}

function renderAction(action: FillAction): HTMLElement {
  const row = document.createElement("div");
  row.className = "action";
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.name = "approved-action";
  checkbox.value = action.actionId;
  checkbox.id = `action-${action.actionId}`;
  checkbox.dataset.classification = action.classification;
  checkbox.dataset.kind = action.kind;
  checkbox.checked = action.classification === "ready";
  checkbox.addEventListener("change", enforceStructuralPass);
  const label = document.createElement("label");
  label.htmlFor = checkbox.id;
  label.textContent = action.displayLabel;
  const pill = document.createElement("span");
  pill.className = `pill ${action.classification}`;
  pill.textContent = action.classification;
  label.append(pill);
  const value = document.createElement("div");
  value.className = "action-value";
  value.textContent = actionPreviewValue(action);
  row.append(checkbox, label, value);
  return row;
}

async function approve(event: Event): Promise<void> {
  event.preventDefault();
  if (!state.captured) return;
  if (
    state.captured.preview.job.sourceState === "closed_at_source" &&
    !byInput("closed-source-confirmation").checked
  ) return;
  const selected = [...document.querySelectorAll<HTMLInputElement>('input[name="approved-action"]:checked')];
  const selectedIds = normalizeApprovedActionIds(
    state.captured.preview.actions,
    selected.map((item) => item.value),
  );
  const selectedSet = new Set(selectedIds);
  const sensitiveIds = selected
    .filter((item) => selectedSet.has(item.value) && item.dataset.classification === "sensitive")
    .map((item) => item.value);
  const previewId = state.captured.preview.previewId;
  const existingAttempt = state.approvalAttempt;
  if (existingAttempt && existingAttempt.previewId === previewId) {
    if (
      !sameIds(existingAttempt.selectedActionIds, selectedIds) ||
      !sameIds(existingAttempt.sensitiveActionIds, sensitiveIds)
    ) {
      showError(new Error("approval_retry_selection_changed_repreview_required"));
      return;
    }
  } else {
    state.approvalAttempt = {
      previewId,
      idempotencyKey: crypto.randomUUID(),
      selectedActionIds: [...selectedIds],
      sensitiveActionIds: [...sensitiveIds],
    };
  }
  const attempt = state.approvalAttempt!;
  setBusy(byButton("approve-button"), true);
  try {
    const approval = await send<ApprovedPreviewResponse>({
      type: "APPROVE_PREVIEW",
      workerEpoch: state.captured.workerEpoch,
      previewId,
      formFingerprint: state.captured.preview.formFingerprint,
      planFingerprint: state.captured.preview.planFingerprint,
      selectedActionIds: selectedIds,
      sensitiveActionIds: sensitiveIds,
      previewActions: state.captured.preview.actions,
      idempotencyKey: attempt.idempotencyKey,
    });
    state.approval = approval;
    // A returned approval is definitive. Lost/error responses intentionally
    // retain the attempt key so the same request can be recovered idempotently.
    state.approvalAttempt = null;
    state.selectedSensitive = sensitiveIds;
    previewCard.hidden = true;
    fillCard.hidden = false;
    text(byId("fill-summary"), `${state.approval.actions.length} approved change${state.approval.actions.length === 1 ? "" : "s"}. Recheck the preview, then fill.`);
  } catch (error) {
    if (isExtensionRestart(error)) renderExtensionRestartRequired();
    else showError(error);
  } finally {
    setBusy(byButton("approve-button"), false);
  }
}

async function fill(): Promise<void> {
  if (!state.active || !state.captured || !state.approval || state.fillResult) return;
  setBusy(byButton("fill-button"), true);
  try {
    state.fillResult = await send<FillResult>({
      type: "APPLY_PREVIEW",
      workerEpoch: state.captured.workerEpoch,
      tabId: state.active.tabId,
      target: state.active.target,
      sessionSalt: state.captured.sessionSalt,
      approval: state.approval,
      sensitiveActionIds: state.selectedSensitive,
    });
    state.resultIdempotencyKey ??= crypto.randomUUID();
    fillCard.hidden = true;
    renderResult(state.fillResult);
    // Page mutation has already happened. Audit reporting is deliberately
    // separate so a local POST failure cannot strand the live undo journal.
    await reportCurrentResult();
  } catch (error) {
    if (isExtensionRestart(error)) renderExtensionRestartRequired();
    else showError(error);
  } finally {
    setBusy(byButton("fill-button"), false);
  }
}

function isExtensionRestart(error: unknown): boolean {
  return error instanceof Error && error.message === "extension_restarted_repreview_required";
}

function renderExtensionRestartRequired(): void {
  previewCard.hidden = true;
  fillCard.hidden = true;
  resultCard.hidden = false;
  text(byId("result-summary"), "The extension restarted. This approval is no longer valid; build a fresh preview.");
  byId("rollback-warning").hidden = true;
  byId("audit-warning").hidden = true;
  byId("undo-button").hidden = true;
  byId("repreview-button").hidden = false;
  byId("confirmation-panel").hidden = true;
}

function reportCurrentResult(): Promise<void> {
  if (state.resultReportPromise) return state.resultReportPromise;
  if (
    !state.approval || !state.fillResult || !state.resultIdempotencyKey ||
    state.resultReported || state.resultReportClosed
  ) return Promise.resolve();
  const task = performResultReport(state.approval, state.fillResult, state.resultIdempotencyKey);
  state.resultReportPromise = task;
  return task.finally(() => {
    if (state.resultReportPromise === task) state.resultReportPromise = null;
  });
}

async function performResultReport(
  approval: ApprovedPreviewResponse,
  result: FillResult,
  idempotencyKey: string,
): Promise<void> {
  const button = byButton("retry-result-report-button");
  setBusy(button, true);
  try {
    await send({
      type: "REPORT_RESULT",
      approval,
      result,
      idempotencyKey,
    });
    state.resultReported = true;
    byId("audit-warning").hidden = true;
  } catch {
    state.resultReported = false;
    text(
      byId("audit-warning-detail"),
      result.reasonCode === "stale_rollback_incomplete"
        ? "Some employer fields may remain changed. Fill cannot run again; review the affected fields manually."
        : "The employer form remains changed. Fill cannot run again, but Undo remains available for this live page.",
    );
    byId("audit-warning").hidden = false;
  } finally {
    setBusy(button, false);
    if (state.resultReportClosed) button.disabled = true;
  }
}

function renderResult(result: FillResult): void {
  resultCard.hidden = false;
  const failed = result.validation.filter((item) => !item.valid).length;
  const rollbackIncomplete = result.status === "manual_fallback" &&
    result.reasonCode === "stale_rollback_incomplete";
  text(
    byId("result-summary"),
    result.status === "filled"
      ? `${result.appliedActionIds.length} change${result.appliedActionIds.length === 1 ? "" : "s"} filled. ${failed ? `${failed} field(s) still fail browser validation.` : "Review every field before Submit."}`
      : rollbackIncomplete
        ? "Automatic rollback was incomplete. Review the affected fields below before doing anything else."
        : `Stopped safely: ${result.reasonCode ?? result.status}. Build a fresh preview or complete the form manually.`,
  );
  renderRollbackWarning(result, rollbackIncomplete);
  byId("audit-warning").hidden = true;
  byId("retry-result-report-button").hidden = false;
  byId("undo-button").hidden = rollbackIncomplete || result.appliedActionIds.length === 0;
  byId("repreview-button").hidden = !result.requiresRepreview;
  byId("confirmation-panel").hidden = result.status !== "filled";
  text(byId("success-signal-status"), "After you personally submit, Jobify can check a small allowlist of success markers.");
}

function renderRollbackWarning(result: FillResult, rollbackIncomplete: boolean): void {
  const warning = byId("rollback-warning");
  const list = byId("rollback-field-list");
  list.replaceChildren();
  warning.hidden = !rollbackIncomplete;
  if (!rollbackIncomplete) return;
  const labels = affectedActionLabels(state.approval?.actions ?? [], result.appliedActionIds);
  for (const label of labels) {
    const item = document.createElement("li");
    item.textContent = label;
    list.append(item);
  }
  if (labels.length < result.appliedActionIds.length) {
    const item = document.createElement("li");
    item.textContent = "Additional approved field(s) — review the entire employer form";
    list.append(item);
  }
}

async function checkSuccess(): Promise<void> {
  if (!state.active) return;
  const button = byButton("check-success-button");
  setBusy(button, true);
  try {
    const outcome = await send<{ detected: boolean; signal: string | null }>({
      type: "DETECT_SUCCESS",
      tabId: state.active.tabId,
      target: state.active.target,
    });
    text(
      byId("success-signal-status"),
      outcome.detected
        ? "A supported success marker is visible. Confirm below only if you personally clicked Submit."
        : "No supported success marker was found. Confirm manually only if you saw acceptance yourself.",
    );
  } catch {
    text(
      byId("success-signal-status"),
      "This page cannot be verified automatically. Confirm manually only if you saw acceptance yourself.",
    );
  } finally {
    setBusy(button, false);
  }
}

async function undo(): Promise<void> {
  if (!state.active || !state.captured || !state.approval) return;
  const undoButton = byButton("undo-button");
  const retryButton = byButton("retry-result-report-button");
  setBusy(undoButton, true);
  // Once Undo starts, a failed fill-result report must never be retried later:
  // that would record `filled` after the page was already restored. An
  // in-flight report is allowed to finish first so persisted order is truthful.
  state.resultReportClosed = true;
  retryButton.hidden = true;
  retryButton.disabled = true;
  try {
    if (state.resultReportPromise) await state.resultReportPromise;
    const outcome = await send<{ restored: number; failed: number; recorded: boolean }>({
      type: "UNDO",
      tabId: state.active.tabId,
      previewId: state.captured.preview.previewId,
      approvalId: state.approval.approvalId,
      idempotencyKey: crypto.randomUUID(),
    });
    text(
      byId("result-summary"),
      `Undo restored ${outcome.restored} change(s)${outcome.failed ? `; ${outcome.failed} require manual review` : ""}${outcome.recorded ? "." : "; the local audit could not be recorded."}`,
    );
    byId("undo-button").hidden = true;
    byId("confirmation-panel").hidden = true;
    if (!state.resultReported) {
      text(
        byId("audit-warning-detail"),
        "The fill audit was not recorded and cannot be retried after Undo. The local Undo result is shown above.",
      );
      byId("audit-warning").hidden = false;
    }
  } catch (error) {
    if (!state.resultReported) {
      text(
        byId("audit-warning-detail"),
        "The fill audit was not recorded and cannot be retried after Undo was attempted. Review the employer form manually.",
      );
      byId("audit-warning").hidden = false;
    }
    showError(error);
  } finally {
    setBusy(undoButton, false);
  }
}

async function confirmApplied(): Promise<void> {
  if (!state.captured || !state.approval || !byInput("submitted-confirmation").checked) return;
  const button = byButton("mark-applied-button");
  setBusy(button, true);
  try {
    await send({
      type: "CONFIRM_APPLIED",
      jobId: state.captured.preview.job.id,
      previewId: state.captured.preview.previewId,
      approvalId: state.approval.approvalId,
      idempotencyKey: crypto.randomUUID(),
    });
    text(byId("result-summary"), "Marked applied in Jobify after your explicit confirmation.");
    byId("confirmation-panel").hidden = true;
  } catch (error) {
    showError(error);
  } finally {
    setBusy(button, false);
  }
}

function resetAfterPreview(): void {
  state.captured = null;
  state.approval = null;
  state.approvalAttempt = null;
  state.fillResult = null;
  state.selectedSensitive = [];
  state.resultIdempotencyKey = null;
  state.resultReported = false;
  state.resultReportClosed = false;
  state.resultReportPromise = null;
  previewCard.hidden = true;
  fillCard.hidden = true;
  resultCard.hidden = true;
  byId("rollback-warning").hidden = true;
  byId("audit-warning").hidden = true;
}

function sameIds(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every((value, index) => value === right[index]);
}

function enforceStructuralPass(): void {
  if (!state.captured) return;
  const boxes = [...document.querySelectorAll<HTMLInputElement>('input[name="approved-action"]')];
  const structuralIds = new Set(
    state.captured.preview.actions.filter(isStructuralAction).map((action) => action.actionId),
  );
  const structuralSelected = boxes.some((box) => box.checked && structuralIds.has(box.value));
  for (const box of boxes) {
    if (!structuralIds.has(box.value)) {
      if (structuralSelected) box.checked = false;
      box.disabled = structuralSelected;
    }
  }
  byId("structure-pass-note").hidden = !structuralSelected;
  const closedUnconfirmed = state.captured.preview.job.sourceState === "closed_at_source" &&
    !byInput("closed-source-confirmation").checked;
  byButton("approve-button").disabled = !boxes.some((box) => box.checked) || closedUnconfirmed;
}

async function send<T = unknown>(message: object): Promise<T> {
  const response: unknown = await chrome.runtime.sendMessage(message);
  if (!response || typeof response !== "object") throw new Error("extension_worker_unavailable");
  const result = response as { ok?: unknown; value?: unknown; error?: unknown };
  if (result.ok !== true) throw new Error(typeof result.error === "string" ? result.error : "extension_operation_failed");
  return result.value as T;
}

function showError(error: unknown): void {
  statusCard.hidden = false;
  connectionStatus.className = "error";
  text(connectionStatus, humanError(error));
}

function humanError(error: unknown): string {
  const code = errorCode(error);
  const messages: Record<string, string> = {
    extension_not_paired: "Pair this browser from the Jobify dashboard first.",
    bridge_disabled: "The local extension bridge is disabled in Jobify.",
    bridge_unreachable: "Local Jobify is not reachable. Keep the dashboard running.",
    unsupported_application_url: "This is not a supported direct Greenhouse or Lever application URL.",
    supported_application_form_not_found: "The page structure is not a supported Greenhouse or Lever form version. Fill manually.",
    stale_preview: "The employer form or saved profile changed. Build a fresh preview.",
    pairing_not_authorized: "This pairing was revoked or expired. Pair again.",
    protocol_version_mismatch: "The extension and Jobify versions do not match.",
    localhost_permission_denied: "Allow local Jobify access to pair this browser.",
    bridge_scope_rejected: "Jobify rejected this application-page scope.",
    job_or_preview_not_found: "This exact application is not retained in Jobify, or the preview expired.",
    bridge_input_rejected: "Jobify rejected the form contract. Fill this page manually.",
    extension_restarted_repreview_required: "The extension restarted. Build a fresh preview before filling.",
    approval_retry_selection_changed_repreview_required: "The approval choices changed after an uncertain response. Build a fresh preview before retrying.",
  };
  return messages[code] ?? `Jobify stopped safely (${code}).`;
}

function errorCode(error: unknown): string {
  return error instanceof Error ? error.message : "extension_operation_failed";
}

function setBusy(button: HTMLButtonElement, busy: boolean): void {
  button.disabled = busy;
  button.setAttribute("aria-busy", String(busy));
}

function byButtonFromForm(event: Event): HTMLButtonElement {
  return (event.currentTarget as HTMLFormElement).querySelector<HTMLButtonElement>('button[type="submit"]')!;
}

function byId(id: string): HTMLElement {
  const element = document.getElementById(id);
  if (!element) throw new Error("sidepanel_element_missing");
  return element;
}

function byInput(id: string): HTMLInputElement {
  return byId(id) as HTMLInputElement;
}

function byButton(id: string): HTMLButtonElement {
  return byId(id) as HTMLButtonElement;
}

function text(element: HTMLElement, value: string): void {
  element.textContent = value;
}

function titleCase(value: string): string {
  return value.charAt(0).toUpperCase() + value.slice(1);
}
