(function () {
  "use strict";

  var pendingRevision = null;
  var initialRevision = null;
  var formIsDirty = false;
  var resumeSuggestionValues = new Map();
  var resumeSuggestionTrigger = null;
  var initialRepeatSections = new Map();
  var pendingDocumentRefresh = null;

  var simpleSuggestionFields = new Set([
    "identity.first_name", "identity.middle_name", "identity.last_name",
    "identity.preferred_name", "contact.email", "contact.phone",
    "contact.address_line1", "contact.address_line2", "contact.city",
    "contact.region", "contact.postal_code", "contact.country",
    "links.linkedin", "links.github", "links.portfolio"
  ]);
  var repeatSuggestionFields = {
    employment: {required: "employer", secondary: "title", date: "start_date"},
    education: {required: "institution", secondary: "degree", date: "start_date"},
    certifications: {required: "name", secondary: "issuer", date: "issued_date"}
  };

  function feedback(message, kind) {
    var target = document.getElementById("profile-feedback");
    if (!target) { return; }
    target.className = "feedback feedback-" + (kind || "info") + " mb-4";
    target.textContent = message;
    target.focus();
  }

  function text(form, name) {
    var field = form.elements.namedItem(name);
    return field ? field.value.trim() : "";
  }

  function compact(value) {
    if (Array.isArray(value)) {
      return value.map(compact);
    }
    if (value && typeof value === "object") {
      var result = {};
      Object.keys(value).forEach(function (key) {
        var item = compact(value[key]);
        if (item !== "" && item !== null && item !== undefined) {
          if (!Array.isArray(item) && typeof item === "object" && Object.keys(item).length === 0) {
            return;
          }
          result[key] = item;
        }
      });
      return result;
    }
    return value;
  }

  function optionalBoolean(raw) {
    if (raw === "true") { return true; }
    if (raw === "false") { return false; }
    return null;
  }

  function lines(raw) {
    return raw.split(/\r?\n/).map(function (item) { return item.trim(); }).filter(Boolean);
  }

  function namedLinks(raw) {
    var seenLabels = new Set();
    return lines(raw).map(function (line, index) {
      var separator = line.indexOf("|");
      if (separator <= 0 || separator === line.length - 1) {
        throw new Error("Other link line " + (index + 1) + " must be Label | https://URL.");
      }
      var label = line.slice(0, separator).trim();
      var url = line.slice(separator + 1).trim();
      if (!label || label.length > 100) {
        throw new Error("Other link line " + (index + 1) + " needs a label of at most 100 characters.");
      }
      var labelKey = label.toLocaleLowerCase();
      if (seenLabels.has(labelKey)) {
        throw new Error("Other link labels must be unique.");
      }
      seenLabels.add(labelKey);
      var parsed;
      try { parsed = new URL(url); } catch (_error) {
        throw new Error("Other link line " + (index + 1) + " has an invalid URL.");
      }
      if (parsed.protocol !== "https:" || !parsed.hostname || parsed.username || parsed.password) {
        throw new Error("Other link line " + (index + 1) + " must use a public HTTPS URL.");
      }
      return {label: label, url: url};
    });
  }

  function optionalNumber(raw) {
    if (!raw) { return null; }
    var result = Number(raw);
    if (!Number.isFinite(result)) { throw new Error("Compensation values must be valid numbers."); }
    return result;
  }

  function repeatEntries(name) {
    var list = document.querySelector('[data-repeat-list="' + name + '"]');
    if (!list) { return []; }
    return Array.from(list.querySelectorAll(":scope > [data-repeat-item]")).map(function (item) {
      var result = {};
      item.querySelectorAll("[data-field]").forEach(function (field) {
        var key = field.dataset.field;
        if (field.type === "checkbox") {
          result[key] = field.checked;
        } else if (field.value.trim()) {
          result[key] = field.value.trim();
        }
      });
      // A current position has no end date. Keep this defensive omission even
      // if a browser or future markup accidentally submits a disabled field.
      if (name === "employment" && result.current) {
        delete result.end_date;
      }
      if (["employment", "education", "certifications"].includes(name) && !result.id) {
        result.id = window.crypto.randomUUID();
        var idField = item.querySelector('[data-field="id"]');
        if (idField) { idField.value = result.id; }
      }
      if (["screening_answers", "sensitive_answers"].includes(name)) {
        var type = result.answer_type;
        if (type === "boolean") {
          if (!/^(true|false)$/i.test(result.value || "")) {
            throw new Error("Boolean answers must be true or false.");
          }
          result.value = result.value.toLowerCase() === "true";
        } else if (type === "number") {
          var number = Number(result.value);
          if (!Number.isFinite(number)) { throw new Error("Numeric answers must be valid numbers."); }
          result.value = number;
        } else if (type === "multi_select") {
          result.value = String(result.value || "").split(",").map(function (value) {
            return value.trim();
          }).filter(Boolean);
        }
      }
      return compact(result);
    });
  }

  function payloadFrom(form) {
    var sensitiveAnswers = repeatEntries("sensitive_answers");
    return {
      facts: compact({
        identity: {
          first_name: text(form, "identity.first_name"),
          middle_name: text(form, "identity.middle_name"),
          last_name: text(form, "identity.last_name"),
          preferred_name: text(form, "identity.preferred_name")
        },
        contact: {
          email: text(form, "contact.email"),
          phone: text(form, "contact.phone"),
          address_line1: text(form, "contact.address_line1"),
          address_line2: text(form, "contact.address_line2"),
          city: text(form, "contact.city"),
          region: text(form, "contact.region"),
          postal_code: text(form, "contact.postal_code"),
          country: text(form, "contact.country").toUpperCase()
        },
        links: {
          linkedin: text(form, "links.linkedin"),
          github: text(form, "links.github"),
          portfolio: text(form, "links.portfolio"),
          other: namedLinks(text(form, "links.other"))
        },
        eligibility: {
          work_authorized: optionalBoolean(text(form, "eligibility.work_authorized")),
          sponsorship_required: optionalBoolean(text(form, "eligibility.sponsorship_required")),
          relocation: optionalBoolean(text(form, "eligibility.relocation")),
          travel: optionalBoolean(text(form, "eligibility.travel"))
        },
        availability: {
          available_from: text(form, "availability.available_from"),
          notice_period: text(form, "availability.notice_period")
        },
        compensation: {
          currency: text(form, "compensation.currency").toUpperCase(),
          period: text(form, "compensation.period"),
          minimum: optionalNumber(text(form, "compensation.minimum")),
          maximum: optionalNumber(text(form, "compensation.maximum"))
        },
        employment: repeatEntries("employment"),
        education: repeatEntries("education"),
        skills: lines(text(form, "skills")),
        certifications: repeatEntries("certifications"),
        screening_answers: repeatEntries("screening_answers")
      }),
      sensitive_facts: sensitiveAnswers.length ? {answers: sensitiveAnswers} : {},
      document_defaults: compact({
        resume: text(form, "document_defaults.resume"),
        cover_letter: text(form, "document_defaults.cover_letter")
      })
    };
  }

  function flattened(value, prefix, result) {
    if (Array.isArray(value)) {
      result[prefix] = JSON.stringify(value);
      return result;
    }
    if (value && typeof value === "object") {
      Object.keys(value).sort().forEach(function (key) {
        flattened(value[key], prefix ? prefix + "." + key : key, result);
      });
      return result;
    }
    result[prefix] = JSON.stringify(value);
    return result;
  }

  function revisionChanges(before, after) {
    var oldValues = flattened(before || {}, "", {});
    var newValues = flattened(after || {}, "", {});
    return Array.from(new Set(Object.keys(oldValues).concat(Object.keys(newValues))))
      .sort()
      .filter(function (path) { return oldValues[path] !== newValues[path]; })
      .map(function (path) {
        if (!(path in oldValues)) { return "Added " + path; }
        if (!(path in newValues)) { return "Removed " + path; }
        return "Changed " + path;
      });
  }

  function renderEditorState() {
    var indicator = document.getElementById("profile-dirty-indicator");
    if (!indicator) { return; }
    var unsaved = formIsDirty || Boolean(pendingRevision);
    indicator.dataset.dirty = unsaved ? "true" : "false";
    if (pendingRevision) {
      indicator.textContent = "Review ready — approval still required";
    } else {
      indicator.textContent = formIsDirty ? "Unsaved profile changes" : "No unsaved changes";
    }
  }

  function refreshDirtyState(form) {
    try {
      formIsDirty = JSON.stringify(payloadFrom(form)) !== JSON.stringify(initialRevision);
    } catch (_error) {
      // An incomplete value can be invalid while the user is still typing. It
      // is nevertheless an unsaved change and must keep the navigation guard.
      formIsDirty = true;
    }
    renderEditorState();
  }

  function hidePendingReview(message) {
    if (!pendingRevision) { return; }
    pendingRevision = null;
    var review = document.getElementById("profile-review");
    var approval = document.getElementById("profile-review-approved");
    var confirm = document.getElementById("profile-confirm-save");
    if (review) { review.classList.add("hidden"); }
    if (approval) { approval.checked = false; }
    if (confirm) { confirm.disabled = true; }
    if (message) { feedback(message, "info"); }
    renderEditorState();
  }

  function syncEmploymentCurrent(item) {
    if (!item) { return; }
    var current = item.querySelector('[data-field="current"]');
    var endDate = item.querySelector('[data-field="end_date"]');
    if (!current || !endDate) { return; }
    if (current.checked) {
      endDate.value = "";
      endDate.disabled = true;
      endDate.setAttribute("aria-disabled", "true");
    } else {
      endDate.disabled = false;
      endDate.removeAttribute("aria-disabled");
    }
  }

  function syncAllEmploymentCurrent(form) {
    form.querySelectorAll('[data-repeat-list="employment"] > [data-repeat-item]').forEach(
      syncEmploymentCurrent
    );
  }

  function captureInitialRepeatSections(form) {
    initialRepeatSections.clear();
    form.querySelectorAll("[data-repeat-list]").forEach(function (list) {
      initialRepeatSections.set(
        list.dataset.repeatList,
        Array.from(list.childNodes).map(function (node) { return node.cloneNode(true); })
      );
    });
  }

  function restoreInitialRepeatSections(form) {
    initialRepeatSections.forEach(function (nodes, name) {
      var list = form.querySelector('[data-repeat-list="' + name + '"]');
      if (!list) { return; }
      list.replaceChildren();
      nodes.forEach(function (node) { list.appendChild(node.cloneNode(true)); });
    });
  }

  function confirmDiscardedDraft(action) {
    if (!formIsDirty && !pendingRevision) { return true; }
    return window.confirm(
      "You have unsaved application-profile changes. " + action +
      " reloads this page and discards that draft. Continue?"
    );
  }

  async function api(url, options) {
    var response = await window.JobifyDashboard.fetch(url, options || {});
    var data = null;
    try { data = await response.json(); } catch (_error) { data = {}; }
    if (!response.ok) {
      var detail = data.detail;
      if (Array.isArray(detail)) {
        detail = detail.map(function (item) { return item.msg; }).join("; ");
      }
      throw new Error(detail || "Jobify could not complete that request.");
    }
    return data;
  }

  function replaceChildrenFrom(target, source) {
    target.replaceChildren();
    Array.from(source.childNodes).forEach(function (node) {
      target.appendChild(document.importNode(node, true));
    });
  }

  function refreshDefaultSelect(form, parsed, name) {
    var current = form.elements.namedItem(name);
    var incoming = parsed.querySelector('[name="' + name + '"]');
    if (!current || !incoming) { return false; }
    var previous = current.value;
    replaceChildrenFrom(current, incoming);
    var previousOption = Array.from(current.options).find(function (option) {
      return option.value === previous;
    });
    if (previousOption && !previousOption.disabled) {
      current.value = previous;
      return false;
    }
    current.value = "";
    return Boolean(previous);
  }

  async function refreshDocumentInterface(form) {
    var response = await window.JobifyDashboard.fetch("/application-profile", {
      headers: {"Accept": "text/html"}
    });
    if (!response.ok) {
      throw new Error("The document changed, but the document panel could not be refreshed.");
    }
    var parsed = new DOMParser().parseFromString(await response.text(), "text/html");
    var currentList = document.getElementById("application-document-list");
    var incomingList = parsed.getElementById("application-document-list");
    if (!currentList || !incomingList) {
      throw new Error("The document changed, but the document panel could not be refreshed.");
    }
    replaceChildrenFrom(currentList, incomingList);
    var defaultCleared = false;
    ["document_defaults.resume", "document_defaults.cover_letter"].forEach(
      function (name) {
        defaultCleared = refreshDefaultSelect(form, parsed, name) || defaultCleared;
      }
    );
    bindDocumentListControls(currentList, form);
    if (defaultCleared) {
      hidePendingReview();
      refreshDirtyState(form);
      feedback(
        "A document used by this draft is no longer available. Review the updated profile again.",
        "info"
      );
    }
    return {defaultCleared: defaultCleared};
  }

  function hideDocumentRefreshRecovery() {
    pendingDocumentRefresh = null;
    var recovery = document.getElementById("document-refresh-recovery");
    var retry = document.getElementById("document-refresh-retry");
    if (recovery) { recovery.classList.add("hidden"); }
    if (retry) { retry.disabled = false; }
  }

  function showDocumentRefreshRecovery(form, message, onRecovered) {
    var recovery = document.getElementById("document-refresh-recovery");
    var explanation = document.getElementById("document-refresh-recovery-message");
    var retry = document.getElementById("document-refresh-retry");
    pendingDocumentRefresh = {
      form: form,
      onRecovered: onRecovered || function () {}
    };
    if (explanation) { explanation.textContent = message; }
    if (recovery) { recovery.classList.remove("hidden"); }
    if (retry) { retry.disabled = false; }
    feedback(
      message + " The completed change will not be submitted again. Use Retry document panel refresh.",
      "error"
    );
  }

  async function refreshAfterDocumentMutation(form, successMessage, onSuccess) {
    try {
      var result = await refreshDocumentInterface(form);
      hideDocumentRefreshRecovery();
      if (onSuccess) { onSuccess(); }
      if (!result.defaultCleared) { feedback(successMessage, "info"); }
    } catch (_error) {
      showDocumentRefreshRecovery(
        form,
        "The document change was saved once, but the page could not load the updated document panel.",
        onSuccess
      );
    }
  }

  function showReview(payload, validated) {
    pendingRevision = {
      facts: validated.normalized_facts || validated.facts || payload.facts,
      sensitive_facts: validated.normalized_sensitive_facts ||
        validated.sensitive_facts || payload.sensitive_facts,
      document_defaults: payload.document_defaults
    };
    var review = document.getElementById("profile-review");
    var preview = document.getElementById("profile-review-json");
    var summary = document.getElementById("profile-review-summary");
    var approved = document.getElementById("profile-review-approved");
    if (!review || !preview || !summary || !approved) { return; }
    preview.textContent = JSON.stringify(pendingRevision, null, 2);
    var changed = revisionChanges(initialRevision, pendingRevision);
    summary.replaceChildren();
    var introduction = document.createElement("p");
    introduction.textContent = changed.length ?
      changed.length + " exact field group(s) differ from the active revision:" :
      "No fact changed; saving would still create a new immutable approval revision.";
    summary.appendChild(introduction);
    if (changed.length) {
      var list = document.createElement("ul");
      list.className = "mt-2 list-disc pl-5";
      changed.forEach(function (description) {
        var item = document.createElement("li");
        item.textContent = description;
        list.appendChild(item);
      });
      summary.appendChild(list);
    }
    approved.checked = false;
    document.getElementById("profile-confirm-save").disabled = true;
    review.classList.remove("hidden");
    renderEditorState();
    review.scrollIntoView({behavior: "smooth", block: "start"});
  }

  function humanSuggestionPath(path) {
    var labels = {
      "identity.first_name": "First name",
      "identity.middle_name": "Middle name",
      "identity.last_name": "Last name",
      "identity.preferred_name": "Preferred name",
      "contact.email": "Email",
      "contact.phone": "Phone",
      "contact.address_line1": "Address line 1",
      "contact.address_line2": "Address line 2",
      "contact.city": "City",
      "contact.region": "Region/state",
      "contact.postal_code": "Postal code",
      "contact.country": "Country code",
      "links.linkedin": "LinkedIn",
      "links.github": "GitHub",
      "links.portfolio": "Portfolio",
      "links.other": "Other public link",
      skills: "Skills",
      employment: "Employment entry",
      education: "Education entry",
      certifications: "Certification entry"
    };
    return labels[path] || path.replaceAll("_", " ");
  }

  function suggestionSummary(value) {
    var summary;
    if (Array.isArray(value)) {
      summary = value.join(", ");
    } else if (value && typeof value === "object") {
      summary = Object.keys(value).filter(function (key) {
        return key !== "id" && value[key] !== "" && value[key] !== null;
      }).map(function (key) {
        return key.replaceAll("_", " ") + ": " + String(value[key]);
      }).join(" · ");
    } else {
      summary = String(value === null || value === undefined ? "" : value);
    }
    return summary.length > 600 ? summary.slice(0, 597) + "…" : summary;
  }

  function normalizedSuggestionText(value) {
    return String(value || "").trim().toLocaleLowerCase().replace(/\s+/g, " ");
  }

  function repeatSuggestionSignature(section, value) {
    var contract = repeatSuggestionFields[section];
    if (!contract || !value || typeof value !== "object" || Array.isArray(value)) {
      return "";
    }
    var required = normalizedSuggestionText(value[contract.required]);
    if (!required) { return ""; }
    return [
      required,
      normalizedSuggestionText(value[contract.secondary]),
      normalizedSuggestionText(value[contract.date])
    ].join("|");
  }

  function suggestionAvailability(form, suggestion) {
    var path = suggestion.field_path;
    if (simpleSuggestionFields.has(path)) {
      var field = form.elements.namedItem(path);
      if (!field || typeof suggestion.value !== "string" || !suggestion.value.trim()) {
        return {available: false, reason: "Unsupported or empty suggestion"};
      }
      return field.value.trim() ?
        {available: false, reason: "Existing value kept — resolve manually"} :
        {available: true, reason: "Empty field"};
    }
    if (path === "skills") {
      var skills = form.elements.namedItem("skills");
      var values = Array.isArray(suggestion.value) ? suggestion.value : [suggestion.value];
      values = values.map(normalizedSuggestionText).filter(Boolean);
      if (!skills || !values.length) {
        return {available: false, reason: "Unsupported or empty suggestion"};
      }
      var existingSkills = lines(skills.value).map(normalizedSuggestionText);
      var hasNewSkill = values.some(function (value) {
        return !existingSkills.includes(value);
      });
      return hasNewSkill ?
        {available: true, reason: existingSkills.length ? "Adds without replacing saved text" : "Empty skills list"} :
        {available: false, reason: "Matching skill already exists"};
    }
    if (path === "links.other") {
      var other = form.elements.namedItem("links.other");
      var proposed = suggestion.value;
      if (!other || !proposed || typeof proposed !== "object" ||
          typeof proposed.label !== "string" || typeof proposed.url !== "string") {
        return {available: false, reason: "Unsupported or empty suggestion"};
      }
      var currentLinks;
      try { currentLinks = namedLinks(other.value); } catch (_error) {
        return {available: false, reason: "Existing link text needs manual review"};
      }
      var duplicateLink = currentLinks.some(function (item) {
        return normalizedSuggestionText(item.label) === normalizedSuggestionText(proposed.label) ||
          item.url === proposed.url;
      });
      return duplicateLink ?
        {available: false, reason: "Matching link already exists"} :
        {available: true, reason: currentLinks.length ? "Adds without replacing saved text" : "Empty link list"};
    }
    if (Object.prototype.hasOwnProperty.call(repeatSuggestionFields, path)) {
      var signature = repeatSuggestionSignature(path, suggestion.value);
      var list = document.querySelector('[data-repeat-list="' + path + '"]');
      if (!signature || !list) {
        return {available: false, reason: "Incomplete structured entry"};
      }
      var duplicate = Array.from(list.querySelectorAll(":scope > [data-repeat-item]")).some(
        function (item) {
          var current = {};
          item.querySelectorAll("[data-field]").forEach(function (field) {
            current[field.dataset.field] = field.type === "checkbox" ?
              field.checked : field.value;
          });
          return repeatSuggestionSignature(path, current) === signature;
        }
      );
      return duplicate ?
        {available: false, reason: "Matching entry already exists"} :
        {available: true, reason: "New reviewed entry"};
    }
    return {available: false, reason: "This field is intentionally not importable"};
  }

  function updateSuggestionApplyState() {
    var apply = document.getElementById("resume-suggestions-apply");
    if (!apply) { return; }
    apply.disabled = !document.querySelector(
      '#resume-suggestions-list input[type="checkbox"]:checked:not(:disabled)'
    );
  }

  function appendSuggestionWarning(root, warning) {
    var item = document.createElement("p");
    item.className = "mt-1";
    item.textContent = String(warning || "").replaceAll("_", " ");
    root.appendChild(item);
  }

  function showResumeSuggestions(result, label, form, trigger) {
    var panel = document.getElementById("resume-suggestions");
    var status = document.getElementById("resume-suggestions-status");
    var warnings = document.getElementById("resume-suggestions-warnings");
    var list = document.getElementById("resume-suggestions-list");
    if (!panel || !status || !warnings || !list) { return; }
    resumeSuggestionValues.clear();
    warnings.replaceChildren();
    list.replaceChildren();
    var suggestions = Array.isArray(result.suggestions) ? result.suggestions : [];
    var pathTotals = new Map();
    var pathIndexes = new Map();
    suggestions.forEach(function (suggestion) {
      if (!suggestion || typeof suggestion.suggestion_id !== "string") { return; }
      pathTotals.set(suggestion.field_path, (pathTotals.get(suggestion.field_path) || 0) + 1);
    });
    if (result.status !== "ready") {
      status.textContent = label + " could not produce local suggestions (" +
        String(result.reason_code || "unsupported_resume").replaceAll("_", " ") + ").";
    } else if (!suggestions.length) {
      status.textContent = label + " contained no safely supported profile suggestions.";
    } else {
      status.textContent = label + " produced " + suggestions.length +
        " unapproved suggestion" + (suggestions.length === 1 ? "" : "s") + ".";
    }
    (Array.isArray(result.warnings) ? result.warnings : []).forEach(function (warning) {
      appendSuggestionWarning(warnings, warning);
    });
    suggestions.forEach(function (suggestion) {
      if (!suggestion || typeof suggestion.suggestion_id !== "string") { return; }
      resumeSuggestionValues.set(suggestion.suggestion_id, suggestion);
      var availability = suggestionAvailability(form, suggestion);
      var card = document.createElement("article");
      card.className = "bg-white border border-emerald-200 rounded-lg p-4";
      var labelElement = document.createElement("label");
      labelElement.className = "flex items-start gap-3";
      var checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "mt-1";
      checkbox.dataset.resumeSuggestionId = suggestion.suggestion_id;
      checkbox.disabled = !availability.available;
      var pathIndex = (pathIndexes.get(suggestion.field_path) || 0) + 1;
      pathIndexes.set(suggestion.field_path, pathIndex);
      checkbox.setAttribute(
        "aria-label",
        "Use " + humanSuggestionPath(suggestion.field_path) + " suggestion " +
        pathIndex + " of " + pathTotals.get(suggestion.field_path)
      );
      checkbox.addEventListener("change", updateSuggestionApplyState);
      var content = document.createElement("span");
      content.className = "min-w-0";
      var title = document.createElement("span");
      title.className = "block text-sm font-medium text-gray-900";
      title.textContent = humanSuggestionPath(suggestion.field_path);
      var value = document.createElement("span");
      value.className = "block text-sm text-gray-700 mt-1 break-words";
      value.textContent = suggestionSummary(suggestion.value);
      var explanation = document.createElement("span");
      explanation.className = "block text-xs text-gray-500 mt-1";
      explanation.textContent = availability.reason + " · " +
        String(suggestion.confidence || "review").replaceAll("_", " ") +
        " confidence · unapproved";
      content.append(title, value, explanation);
      labelElement.append(checkbox, content);
      card.appendChild(labelElement);
      list.appendChild(card);
    });
    resumeSuggestionTrigger = trigger || document.activeElement;
    panel.classList.remove("hidden");
    updateSuggestionApplyState();
    panel.scrollIntoView({behavior: "smooth", block: "start"});
    panel.focus({preventScroll: true});
  }

  function closeResumeSuggestions() {
    resumeSuggestionValues.clear();
    document.getElementById("resume-suggestions-list").replaceChildren();
    document.getElementById("resume-suggestions").classList.add("hidden");
    updateSuggestionApplyState();
    var trigger = resumeSuggestionTrigger;
    resumeSuggestionTrigger = null;
    if (trigger && trigger.isConnected && !trigger.disabled) { trigger.focus(); }
  }

  function applyResumeSuggestion(form, suggestion) {
    if (!suggestionAvailability(form, suggestion).available) { return false; }
    var path = suggestion.field_path;
    if (simpleSuggestionFields.has(path)) {
      form.elements.namedItem(path).value = suggestion.value;
      return true;
    }
    if (path === "skills") {
      var skillsField = form.elements.namedItem("skills");
      var existing = lines(skillsField.value);
      var existingKeys = existing.map(normalizedSuggestionText);
      var proposedSkills = Array.isArray(suggestion.value) ? suggestion.value : [suggestion.value];
      proposedSkills.forEach(function (value) {
        var cleaned = String(value || "").trim();
        if (cleaned && !existingKeys.includes(normalizedSuggestionText(cleaned))) {
          existing.push(cleaned);
          existingKeys.push(normalizedSuggestionText(cleaned));
        }
      });
      skillsField.value = existing.join("\n");
      return true;
    }
    if (path === "links.other") {
      var otherField = form.elements.namedItem("links.other");
      var line = suggestion.value.label + " | " + suggestion.value.url;
      otherField.value = otherField.value.trim() ? otherField.value.trim() + "\n" + line : line;
      return true;
    }
    var contract = repeatSuggestionFields[path];
    var template = document.getElementById("profile-template-" + path);
    var list = document.querySelector('[data-repeat-list="' + path + '"]');
    if (!contract || !template || !list) { return false; }
    list.appendChild(template.content.cloneNode(true));
    var item = list.lastElementChild;
    item.querySelectorAll("[data-field]").forEach(function (field) {
      var key = field.dataset.field;
      if (!Object.prototype.hasOwnProperty.call(suggestion.value, key) || key === "id") {
        return;
      }
      if (field.type === "checkbox") {
        field.checked = suggestion.value[key] === true;
      } else {
        field.value = String(suggestion.value[key]);
      }
    });
    if (path === "employment") { syncEmploymentCurrent(item); }
    return true;
  }

  function applySelectedResumeSuggestions(form) {
    var selected = Array.from(document.querySelectorAll(
      '#resume-suggestions-list input[data-resume-suggestion-id]:checked:not(:disabled)'
    ));
    var applied = 0;
    var skipped = 0;
    selected.forEach(function (checkbox) {
      var suggestion = resumeSuggestionValues.get(checkbox.dataset.resumeSuggestionId);
      if (suggestion && applyResumeSuggestion(form, suggestion)) {
        applied += 1;
        checkbox.checked = false;
        checkbox.disabled = true;
        var explanation = checkbox.closest("article").querySelector(".text-gray-500");
        if (explanation) { explanation.textContent = "Applied to this unsaved profile · approval required"; }
      } else {
        skipped += 1;
        checkbox.checked = false;
        checkbox.disabled = true;
      }
    });
    if (applied) {
      hidePendingReview("Résumé suggestions changed the form. Review the updated values before saving.");
      refreshDirtyState(form);
    }
    updateSuggestionApplyState();
    feedback(
      applied + " résumé suggestion" + (applied === 1 ? "" : "s") +
      " applied to the unsaved profile" +
      (skipped ? "; " + skipped + " skipped because the form changed" : "") + ".",
      skipped && !applied ? "error" : "info"
    );
  }

  function bindDocumentListControls(root, form) {
    root.querySelectorAll("[data-document-version-form]").forEach(function (versionForm) {
      if (versionForm.dataset.jobifyBound === "true") { return; }
      versionForm.dataset.jobifyBound = "true";
      versionForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        var submit = versionForm.querySelector("button[type=submit]");
        var fileInput = versionForm.elements.namedItem("file");
        if (!fileInput || !fileInput.files || !fileInput.files[0]) { return; }
        submit.disabled = true;
        try {
          var upload = new FormData();
          upload.append("file", fileInput.files[0]);
          await api("/api/application-documents/" +
            encodeURIComponent(versionForm.dataset.documentId) + "/versions", {
              method: "POST", body: upload
            });
          await refreshAfterDocumentMutation(
            form,
            "Document version imported. Your unsaved profile and review are unchanged."
          );
        } catch (error) {
          submit.disabled = false;
          feedback(error.message, "error");
        }
      });
    });

    root.querySelectorAll("[data-archive-document]").forEach(function (button) {
      if (button.dataset.jobifyBound === "true") { return; }
      button.dataset.jobifyBound = "true";
      button.addEventListener("click", async function () {
        button.disabled = true;
        try {
          await api("/api/application-documents/" + encodeURIComponent(button.dataset.archiveDocument) + "/archive", {method: "POST"});
          await refreshAfterDocumentMutation(
            form,
            "Document archived. Your unsaved profile and review are unchanged."
          );
        } catch (error) {
          button.disabled = false;
          feedback(error.message, "error");
        }
      });
    });

    root.querySelectorAll("[data-resume-suggestions]").forEach(function (button) {
      if (button.dataset.jobifyBound === "true") { return; }
      button.dataset.jobifyBound = "true";
      button.addEventListener("click", async function () {
        button.disabled = true;
        try {
          var result = await api(
            "/api/application-documents/" + encodeURIComponent(button.dataset.documentId) +
            "/versions/" + encodeURIComponent(button.dataset.documentVersionId) +
            "/profile-suggestions",
            {method: "POST"}
          );
          feedback("Local résumé suggestions are ready for review. Nothing was applied.", "info");
          showResumeSuggestions(
            result, button.dataset.documentVersionLabel || "Selected résumé", form, button
          );
        } catch (error) {
          feedback(error.message, "error");
        } finally {
          button.disabled = false;
        }
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var form = document.getElementById("application-profile-form");
    if (form) {
      syncAllEmploymentCurrent(form);
      captureInitialRepeatSections(form);
      try { initialRevision = payloadFrom(form); } catch (_error) { initialRevision = null; }
      renderEditorState();
      document.querySelectorAll("[data-add-repeat]").forEach(function (button) {
        button.addEventListener("click", function () {
          var name = button.dataset.addRepeat;
          var template = document.getElementById("profile-template-" + name);
          var list = document.querySelector('[data-repeat-list="' + name + '"]');
          if (!template || !list) { return; }
          var clone = template.content.cloneNode(true);
          list.appendChild(clone);
          if (name === "employment") { syncEmploymentCurrent(list.lastElementChild); }
          hidePendingReview("The form changed after review. Review the updated values again before saving.");
          refreshDirtyState(form);
          var first = list.lastElementChild.querySelector("input, select, textarea");
          if (first) { first.focus(); }
        });
      });
      form.addEventListener("click", function (event) {
        var remove = event.target.closest("[data-remove-repeat]");
        if (!remove) { return; }
        var item = remove.closest("[data-repeat-item]");
        if (item) {
          item.remove();
          hidePendingReview("The form changed after review. Review the updated values again before saving.");
          refreshDirtyState(form);
        }
      });
      var onFormChange = function (event) {
        if (event.target.matches('[data-field="current"]')) {
          syncEmploymentCurrent(event.target.closest("[data-repeat-item]"));
        }
        hidePendingReview("The form changed after review. Review the updated values again before saving.");
        refreshDirtyState(form);
      };
      form.addEventListener("input", onFormChange);
      form.addEventListener("change", onFormChange);
      form.addEventListener("reset", function () {
        window.setTimeout(function () {
          restoreInitialRepeatSections(form);
          syncAllEmploymentCurrent(form);
          hidePendingReview();
          refreshDirtyState(form);
          feedback("Unsaved profile changes were reset to the loaded revision.", "info");
        }, 0);
      });
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        try {
          var payload = payloadFrom(form);
          var validated = await api("/api/application-profile/revisions/validate", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
              facts: payload.facts,
              sensitive_facts: payload.sensitive_facts
            })
          });
          showReview(payload, validated);
          feedback("Validation passed. Review the exact revision before saving.", "info");
        } catch (error) {
          feedback(error.message, "error");
        }
      });
    }

    var approval = document.getElementById("profile-review-approved");
    var confirm = document.getElementById("profile-confirm-save");
    if (approval && confirm) {
      approval.addEventListener("change", function () {
        confirm.disabled = !approval.checked;
      });
      confirm.addEventListener("click", async function () {
        if (!pendingRevision || !approval.checked) { return; }
        confirm.disabled = true;
        try {
          await api("/api/application-profile/revisions", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(Object.assign({}, pendingRevision, {
              expected_state_revision: Number(form.dataset.stateRevision || "0")
            }))
          });
          formIsDirty = false;
          pendingRevision = null;
          renderEditorState();
          window.location.reload();
        } catch (error) {
          confirm.disabled = false;
          feedback(error.message, "error");
        }
      });
    }

    var cancel = document.getElementById("profile-cancel-review");
    if (cancel) {
      cancel.addEventListener("click", function () {
        pendingRevision = null;
        document.getElementById("profile-review").classList.add("hidden");
        renderEditorState();
        form.querySelector("input, select, textarea").focus();
      });
    }

    document.querySelectorAll(".profile-activate").forEach(function (button) {
      button.addEventListener("click", async function () {
        if (!confirmDiscardedDraft("Activating another revision")) { return; }
        button.disabled = true;
        try {
          await api("/api/application-profile/revisions/" + encodeURIComponent(button.dataset.revisionId) + "/activate", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({expected_state_revision: Number(form.dataset.stateRevision || "0")})
          });
          formIsDirty = false;
          pendingRevision = null;
          renderEditorState();
          window.location.reload();
        } catch (error) {
          button.disabled = false;
          feedback(error.message, "error");
        }
      });
    });

    var documentForm = document.getElementById("document-import-form");
    if (documentForm) {
      documentForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        var submit = documentForm.querySelector("button[type=submit]");
        submit.disabled = true;
        var created;
        try {
          created = await api("/api/application-documents", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
              kind: text(documentForm, "kind"),
              label: text(documentForm, "label")
            })
          });
        } catch (error) {
          submit.disabled = false;
          feedback(error.message, "error");
          return;
        }
        try {
          var upload = new FormData();
          upload.append("file", documentForm.elements.namedItem("file").files[0]);
          await api("/api/application-documents/" + encodeURIComponent(created.id) + "/versions", {
            method: "POST", body: upload
          });
        } catch (error) {
          showDocumentRefreshRecovery(
            form,
            "The document container was saved once, but its file import did not finish cleanly. Refresh the panel and use Add a new immutable version if needed.",
            function () {
              documentForm.reset();
              submit.disabled = false;
            }
          );
          return;
        }
        await refreshAfterDocumentMutation(
          form,
          "Document imported. Your unsaved profile and review are unchanged.",
          function () {
            documentForm.reset();
            submit.disabled = false;
          }
        );
      });
    }

    var documentList = document.getElementById("application-document-list");
    if (documentList && form) { bindDocumentListControls(documentList, form); }

    var suggestionsApply = document.getElementById("resume-suggestions-apply");
    if (suggestionsApply && form) {
      suggestionsApply.addEventListener("click", function () {
        applySelectedResumeSuggestions(form);
      });
    }
    var suggestionsClose = document.getElementById("resume-suggestions-close");
    if (suggestionsClose) {
      suggestionsClose.addEventListener("click", closeResumeSuggestions);
    }

    var documentRefreshRetry = document.getElementById("document-refresh-retry");
    if (documentRefreshRetry) {
      documentRefreshRetry.addEventListener("click", async function () {
        if (!pendingDocumentRefresh) { return; }
        var recovery = pendingDocumentRefresh;
        documentRefreshRetry.disabled = true;
        try {
          var result = await refreshDocumentInterface(recovery.form);
          recovery.onRecovered();
          hideDocumentRefreshRecovery();
          if (!result.defaultCleared) {
            feedback(
              "Document panel refreshed. The earlier document change was not submitted again.",
              "info"
            );
          }
        } catch (_error) {
          documentRefreshRetry.disabled = false;
          feedback(
            "The saved document change is unchanged, but the panel still could not refresh. Retry only the panel refresh.",
            "error"
          );
        }
      });
    }

    var pairing = document.getElementById("create-pairing-code");
    if (pairing) {
      pairing.addEventListener("click", async function () {
        pairing.disabled = true;
        try {
          var data = await api("/api/autofill/pairing-attempts", {method: "POST"});
          document.getElementById("pairing-code").textContent = data.code;
          document.getElementById("pairing-code-result").classList.remove("hidden");
          pairing.disabled = false;
        } catch (error) {
          pairing.disabled = false;
          feedback(error.message, "error");
        }
      });
    }

    document.querySelectorAll("[data-revoke-pairing]").forEach(function (button) {
      button.addEventListener("click", async function () {
        if (!confirmDiscardedDraft("Revoking this extension pairing")) { return; }
        button.disabled = true;
        try {
          await api("/api/autofill/pairings/" + encodeURIComponent(button.dataset.revokePairing) + "/revoke", {method: "POST"});
          formIsDirty = false;
          pendingRevision = null;
          renderEditorState();
          window.location.reload();
        } catch (error) {
          button.disabled = false;
          feedback(error.message, "error");
        }
      });
    });

    window.addEventListener("beforeunload", function (event) {
      if (!formIsDirty && !pendingRevision) { return; }
      event.preventDefault();
      event.returnValue = "";
    });
  });
}());
