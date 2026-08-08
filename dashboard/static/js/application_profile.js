(function () {
  "use strict";

  var pendingRevision = null;
  var profileReviewGeneration = 0;
  var activeProfileValidation = null;
  var profileSaveInFlight = false;
  var initialRevision = null;
  var formIsDirty = false;
  var resumeAutofillBatch = null;
  var resumeAutofillGeneration = 0;
  var initialRepeatSections = new Map();
  var pendingDocumentRefresh = null;

  var resumeCollectionLimits = {
    skills: 500,
    "links.other": 20,
    employment: 100,
    education: 100,
    certifications: 100
  };

  var simpleSuggestionFields = new Set([
    "identity.first_name", "identity.middle_name", "identity.last_name",
    "identity.preferred_name", "contact.email", "contact.phone",
    "contact.address_line1", "contact.address_line2", "contact.city",
    "contact.region", "contact.postal_code",
    "links.linkedin", "links.github", "links.portfolio"
  ]);
  var repeatSuggestionFields = {
    employment: {required: "employer", secondary: "title", date: "start_date"},
    education: {required: "institution", secondary: "degree", date: "start_date"},
    certifications: {required: "name", secondary: "issuer", date: "issued_date"}
  };

  function feedback(message, kind, moveFocus, allowDuringSave) {
    if (profileSaveInFlight && !allowDuringSave) { return; }
    var target = document.getElementById("profile-feedback");
    if (!target) { return; }
    target.className = "feedback feedback-" + (kind || "info") + " mb-4";
    target.textContent = message;
    if (moveFocus) { target.focus(); }
  }

  function text(form, name) {
    var field = form.elements.namedItem(name);
    return field ? field.value.trim() : "";
  }

  function checked(form, name) {
    var field = form.elements.namedItem(name);
    return Boolean(field && field.checked);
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
      if (name === "eligibility_countries") {
        if (result.country) { result.country = result.country.toUpperCase(); }
        ["work_authorized", "sponsorship_required"].forEach(function (key) {
          if (Object.prototype.hasOwnProperty.call(result, key)) {
            result[key] = optionalBoolean(result[key]);
          }
        });
      }
      return compact(result);
    });
  }

  function payloadFrom(form) {
    var sensitiveAnswers = repeatEntries("sensitive_answers");
    var eligibilityFacts = {
      countries: repeatEntries("eligibility_countries"),
      relocation: optionalBoolean(text(form, "eligibility.relocation")),
      travel: optionalBoolean(text(form, "eligibility.travel"))
    };
    var legacyWorkAuthorized = text(form, "eligibility.legacy_work_authorized");
    if (legacyWorkAuthorized &&
        !checked(form, "eligibility.remove_legacy_work_authorized")) {
      eligibilityFacts.work_authorized = optionalBoolean(legacyWorkAuthorized);
    }
    var legacySponsorshipRequired = text(
      form, "eligibility.legacy_sponsorship_required"
    );
    if (legacySponsorshipRequired &&
        !checked(form, "eligibility.remove_legacy_sponsorship_required")) {
      eligibilityFacts.sponsorship_required = optionalBoolean(
        legacySponsorshipRequired
      );
    }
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
          phone_country: text(form, "contact.phone_country").toUpperCase(),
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
        eligibility: eligibilityFacts,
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
        var beforeEmpty = !(path in oldValues) || ["\"\"", "null", "[]", "{}"]
          .includes(oldValues[path]);
        var afterEmpty = !(path in newValues) || ["\"\"", "null", "[]", "{}"]
          .includes(newValues[path]);
        return {
          action: beforeEmpty && !afterEmpty ? "added" :
            !beforeEmpty && afterEmpty ? "removed" : "updated",
          label: humanReviewPath(path)
        };
      });
  }

  function humanReviewPath(path) {
    var labels = {
      "facts.identity.first_name": "First name",
      "facts.identity.middle_name": "Middle name",
      "facts.identity.last_name": "Last name",
      "facts.identity.preferred_name": "Preferred name",
      "facts.contact.email": "Email",
      "facts.contact.phone": "Phone number",
      "facts.contact.phone_country": "Phone country/region",
      "facts.contact.address_line1": "Address line 1",
      "facts.contact.address_line2": "Address line 2",
      "facts.contact.city": "City",
      "facts.contact.region": "State or region",
      "facts.contact.postal_code": "Postal code",
      "facts.contact.country": "Country/region of residence",
      "facts.links.linkedin": "LinkedIn",
      "facts.links.github": "GitHub",
      "facts.links.portfolio": "Portfolio",
      "facts.links.other": "Other public links",
      "facts.eligibility.countries": "Country-specific work eligibility",
      "facts.eligibility.work_authorized": "Older unscoped work authorization",
      "facts.eligibility.sponsorship_required": "Older unscoped sponsorship requirement",
      "facts.eligibility.relocation": "Relocation preference",
      "facts.eligibility.travel": "Travel preference",
      "facts.availability.available_from": "Available-from date",
      "facts.availability.notice_period": "Notice period",
      "facts.compensation.currency": "Compensation currency",
      "facts.compensation.period": "Compensation period",
      "facts.compensation.minimum": "Minimum compensation",
      "facts.compensation.maximum": "Maximum compensation",
      "facts.employment": "Work history",
      "facts.education": "Education",
      "facts.skills": "Skills",
      "facts.certifications": "Certifications",
      "facts.screening_answers": "Reusable screening answers",
      "sensitive_facts.answers": "Sensitive declarations",
      "document_defaults.resume": "Default résumé",
      "document_defaults.cover_letter": "Default cover letter"
    };
    if (labels[path]) { return labels[path]; }
    var fallback = path.split(".").pop().replaceAll("_", " ");
    return fallback.charAt(0).toLocaleUpperCase() + fallback.slice(1);
  }

  function renderEditorState() {
    var indicator = document.getElementById("profile-dirty-indicator");
    if (!indicator) { return; }
    var unsaved = formIsDirty || Boolean(pendingRevision);
    indicator.dataset.dirty = unsaved ? "true" : "false";
    if (pendingRevision) {
      indicator.textContent = "Review ready — choose Approve & save profile";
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

  function setReviewValidationBusy(form, generation) {
    activeProfileValidation = generation;
    form.setAttribute("aria-busy", "true");
    form.querySelectorAll('button[type="submit"]').forEach(function (button) {
      button.disabled = true;
    });
  }

  function finishReviewValidation(form, generation) {
    if (activeProfileValidation !== generation) { return; }
    activeProfileValidation = null;
    form.removeAttribute("aria-busy");
    form.querySelectorAll('button[type="submit"]').forEach(function (button) {
      button.disabled = false;
    });
  }

  function supersedeReviewValidation() {
    if (activeProfileValidation === null) { return; }
    activeProfileValidation = null;
    var form = document.getElementById("application-profile-form");
    if (!form) { return; }
    form.removeAttribute("aria-busy");
    form.querySelectorAll('button[type="submit"]').forEach(function (button) {
      button.disabled = false;
    });
  }

  function setProfileSaving(saving) {
    if (saving && !profileSaveInFlight) {
      // A document upload may finish, but an extraction started against the
      // pre-save draft must not apply after this immutable revision is fenced.
      resumeAutofillGeneration += 1;
    }
    profileSaveInFlight = saving;
    var workspace = document.getElementById("application-profile-workspace");
    if (!workspace) { return; }
    workspace.inert = saving;
    workspace.classList.toggle("profile-saving", saving);
    if (saving) {
      workspace.setAttribute("aria-busy", "true");
    } else {
      workspace.removeAttribute("aria-busy");
    }
  }

  function hidePendingReview(message) {
    if (profileSaveInFlight) { return; }
    profileReviewGeneration += 1;
    supersedeReviewValidation();
    if (!pendingRevision) { return; }
    pendingRevision = null;
    var review = document.getElementById("profile-review");
    var confirm = document.getElementById("profile-confirm-save");
    if (review) { review.classList.add("hidden"); }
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

  function syncEligibilityRowLabels(form) {
    var list = form.querySelector('[data-repeat-list="eligibility_countries"]');
    if (!list) { return; }
    Array.from(list.querySelectorAll(":scope > [data-repeat-item]")).forEach(
      function (item, index) {
        var number = index + 1;
        var country = item.querySelector('[data-field="country"]');
        var authorization = item.querySelector('[data-field="work_authorized"]');
        var sponsorship = item.querySelector('[data-field="sponsorship_required"]');
        if (country) {
          country.setAttribute(
            "aria-label", "Application country or region for eligibility row " + number
          );
        }
        if (authorization) {
          authorization.setAttribute(
            "aria-label", "Work authorization for eligibility row " + number
          );
        }
        if (sponsorship) {
          sponsorship.setAttribute(
            "aria-label", "Sponsorship requirement for eligibility row " + number
          );
        }
      }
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
    var confirm = document.getElementById("profile-confirm-save");
    if (!review || !preview || !summary || !confirm) { return; }
    review.classList.remove("hidden");
    preview.textContent = JSON.stringify(pendingRevision, null, 2);
    var changed = revisionChanges(initialRevision, pendingRevision);
    summary.replaceChildren();
    var introduction = document.createElement("p");
    introduction.textContent = changed.length ?
      changed.length + " profile change" + (changed.length === 1 ? " is" : "s are") +
        " ready to save:" :
      "No profile values changed. Saving would create another approved version.";
    summary.appendChild(introduction);
    if (changed.length) {
      var list = document.createElement("ul");
      list.className = "mt-2 list-disc pl-5";
      changed.forEach(function (change) {
        var item = document.createElement("li");
        item.textContent = change.label + " will be " + change.action + ".";
        list.appendChild(item);
      });
      summary.appendChild(list);
    }
    confirm.disabled = false;
    renderEditorState();
    review.scrollIntoView({behavior: "smooth", block: "start"});
    review.focus({preventScroll: true});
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
      var newSkills = values.filter(function (value, index) {
        return !existingSkills.includes(value) && values.indexOf(value) === index;
      });
      if (existingSkills.length + newSkills.length > resumeCollectionLimits.skills) {
        return {available: false, reason: "Profile skill limit reached"};
      }
      return newSkills.length ?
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
      if (currentLinks.length >= resumeCollectionLimits["links.other"]) {
        return {available: false, reason: "Other-link limit reached"};
      }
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
      if (list.querySelectorAll(":scope > [data-repeat-item]").length >=
          resumeCollectionLimits[path]) {
        return {available: false, reason: "Profile entry limit reached"};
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

  function repeatItemState(item) {
    var state = {};
    item.querySelectorAll("[data-field]").forEach(function (field) {
      state[field.dataset.field] = field.type === "checkbox" ? field.checked : field.value;
    });
    return JSON.stringify(state);
  }

  function markResumeDraftMutation(mutation, batchId, sourceLabel) {
    if (!mutation || !batchId || !mutation.element) { return; }
    var element = mutation.element;
    if (element.dataset.resumeAutofillBatch === batchId) { return; }
    element.dataset.resumeAutofillOriginalTitle = element.getAttribute("title") || "";
    element.dataset.resumeAutofillOriginalDescribedby =
      element.getAttribute("aria-describedby") || "";
    element.classList.add("resume-derived-draft");
    element.dataset.resumeAutofillBatch = batchId;
    element.title = "Unsaved draft value from " + sourceLabel;
    var descriptionId = "resume-autofill-field-description";
    var describedBy = element.getAttribute("aria-describedby") || "";
    if (!describedBy.split(/\s+/).includes(descriptionId)) {
      element.setAttribute("aria-describedby", (describedBy + " " + descriptionId).trim());
    }
    var badgeHost = element.matches("[data-repeat-item]") ?
      element : element.closest("label");
    if (badgeHost) {
      var badge = document.createElement("span");
      badge.id = "resume-source-" + window.crypto.randomUUID();
      badge.className = "resume-source-badge";
      badge.textContent = "From résumé";
      element.dataset.resumeSourceBadgeId = badge.id;
      if (element.matches("[data-repeat-item]")) {
        element.insertBefore(badge, element.firstChild);
      } else {
        badgeHost.insertBefore(badge, element);
      }
    }
  }

  function clearResumeDraftDecoration(element) {
    if (!element) { return; }
    var badgeId = element.dataset.resumeSourceBadgeId;
    if (badgeId) {
      var badge = document.getElementById(badgeId);
      if (badge) { badge.remove(); }
    }
    if (element.hasAttribute("data-resume-autofill-original-describedby")) {
      var originalDescribedBy = element.dataset.resumeAutofillOriginalDescribedby;
      if (originalDescribedBy) {
        element.setAttribute("aria-describedby", originalDescribedBy);
      } else {
        element.removeAttribute("aria-describedby");
      }
    }
    if (element.hasAttribute("data-resume-autofill-original-title")) {
      var originalTitle = element.dataset.resumeAutofillOriginalTitle;
      if (originalTitle) {
        element.setAttribute("title", originalTitle);
      } else {
        element.removeAttribute("title");
      }
    }
    element.classList.remove("resume-derived-draft");
    element.removeAttribute("data-resume-autofill-batch");
    element.removeAttribute("data-resume-source-badge-id");
    element.removeAttribute("data-resume-autofill-original-describedby");
    element.removeAttribute("data-resume-autofill-original-title");
  }

  function applyResumeSuggestion(form, suggestion, batchId, sourceLabel) {
    if (!suggestionAvailability(form, suggestion).available) { return null; }
    var path = suggestion.field_path;
    if (simpleSuggestionFields.has(path)) {
      var simpleField = form.elements.namedItem(path);
      var simpleMutation = {
        kind: "value",
        field_path: path,
        element: simpleField,
        before: simpleField.value
      };
      simpleField.value = suggestion.value;
      simpleMutation.after = simpleField.value;
      markResumeDraftMutation(simpleMutation, batchId, sourceLabel);
      return simpleMutation;
    }
    if (path === "skills") {
      var skillsField = form.elements.namedItem("skills");
      var skillsMutation = {
        kind: "value",
        field_path: path,
        element: skillsField,
        before: skillsField.value
      };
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
      skillsMutation.after = skillsField.value;
      markResumeDraftMutation(skillsMutation, batchId, sourceLabel);
      return skillsMutation;
    }
    if (path === "links.other") {
      var otherField = form.elements.namedItem("links.other");
      var linkMutation = {
        kind: "value",
        field_path: path,
        element: otherField,
        before: otherField.value
      };
      var line = suggestion.value.label + " | " + suggestion.value.url;
      otherField.value = otherField.value.trim() ? otherField.value.trim() + "\n" + line : line;
      linkMutation.after = otherField.value;
      markResumeDraftMutation(linkMutation, batchId, sourceLabel);
      return linkMutation;
    }
    var contract = repeatSuggestionFields[path];
    var template = document.getElementById("profile-template-" + path);
    var list = document.querySelector('[data-repeat-list="' + path + '"]');
    if (!contract || !template || !list) { return null; }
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
    var generatedId = item.querySelector('[data-field="id"]');
    if (generatedId && !generatedId.value) {
      generatedId.value = window.crypto.randomUUID();
    }
    var repeatMutation = {
      kind: "node",
      field_path: path,
      element: item,
      parent: list,
      before: null,
      after: repeatItemState(item)
    };
    markResumeDraftMutation(repeatMutation, batchId, sourceLabel);
    return repeatMutation;
  }

  function safeReason(value) {
    return String(value || "").replaceAll("_", " ");
  }

  function showResumeAutofillSummary(
    label, result, applied, skipped, operation, appliedGroups
  ) {
    var panel = document.getElementById("resume-autofill-summary");
    var title = document.getElementById("resume-autofill-title");
    var status = document.getElementById("resume-autofill-status");
    var detail = document.getElementById("resume-autofill-detail");
    var undo = document.getElementById("resume-autofill-undo");
    if (!panel || !title || !status || !detail || !undo) { return; }
    if (result.status !== "ready") {
      title.textContent = operation === "import" ?
        "Résumé saved, profile unchanged" : "Résumé could not be read";
      status.textContent = operation === "import" ?
        label + " was imported, but no profile fields were filled (" +
          safeReason(result.reason_code || "unsupported resume") + ")." :
        "No profile fields were filled from " + label + " (" +
          safeReason(result.reason_code || "unsupported resume") + ").";
    } else if (applied) {
      title.textContent = "Résumé filled this draft";
      status.textContent = appliedGroups + " profile area" +
        (appliedGroups === 1 ? " was" : "s were") + " filled from " + label + ".";
    } else {
      title.textContent = "No new résumé fields to add";
      status.textContent = label + " had no clear new values for the empty profile fields.";
    }
    var details = [];
    if (skipped) {
      details.push(skipped + " résumé item" + (skipped === 1 ? " was" : "s were") +
        " left unchanged because " + (skipped === 1 ? "it was" : "they were") +
        " already filled, repeated, unclear, or outside a profile limit");
    }
    (Array.isArray(result.warnings) ? result.warnings : []).forEach(function (warning) {
      details.push(safeReason(warning));
    });
    detail.textContent = details.length ? details.join(" · ") : applied ?
      "Nothing is saved until you choose Review changes and then Approve & save profile." :
      "Your current profile draft was not changed.";
    undo.disabled = !resumeAutofillBatch || !resumeAutofillBatch.mutations.length;
    panel.classList.remove("hidden");
    if (result.status !== "ready") { panel.focus({preventScroll: true}); }
  }

  function hideResumeAutofillSummary() {
    var panel = document.getElementById("resume-autofill-summary");
    if (panel) { panel.classList.add("hidden"); }
  }

  function clearResumeDraftMarks() {
    document.querySelectorAll("[data-resume-autofill-batch]").forEach(function (element) {
      clearResumeDraftDecoration(element);
    });
  }

  function automaticSuggestionCandidates(suggestions) {
    var scalarGroups = new Map();
    var candidates = [];
    var skipped = 0;
    suggestions.forEach(function (suggestion) {
      if (!suggestion || typeof suggestion.suggestion_id !== "string") {
        skipped += 1;
        return;
      }
      if (simpleSuggestionFields.has(suggestion.field_path)) {
        if (!scalarGroups.has(suggestion.field_path)) {
          scalarGroups.set(suggestion.field_path, []);
        }
        scalarGroups.get(suggestion.field_path).push(suggestion);
      } else {
        candidates.push(suggestion);
      }
    });
    scalarGroups.forEach(function (values) {
      if (values.length === 1) {
        candidates.push(values[0]);
      } else {
        skipped += values.length;
      }
    });
    return {candidates: candidates, skipped: skipped};
  }

  function beginResumeAutofillOperation() {
    // Keep the current batch marked and undoable until a newer extraction has
    // at least one safe value to apply. A failed or no-op read must not erase
    // the provenance and undo boundary of the last successful fill.
    var generation = ++resumeAutofillGeneration;
    hidePendingReview(
      "Résumé extraction started. Review the current draft again after it finishes."
    );
    return generation;
  }

  async function autofillResumeDraft(form, version, sourceLabel, operation, generation) {
    var operationGeneration = generation || beginResumeAutofillOperation();
    if (operationGeneration !== resumeAutofillGeneration) {
      return {result: null, applied: 0, skipped: 0, stale: true};
    }
    var result = await api(
      "/api/application-documents/" + encodeURIComponent(version.document_id) +
      "/versions/" + encodeURIComponent(version.id) + "/profile-suggestions",
      {method: "POST"}
    );
    if (operationGeneration !== resumeAutofillGeneration) {
      return {result: result, applied: 0, skipped: 0, stale: true};
    }
    var suggestions = result.status === "ready" && Array.isArray(result.suggestions) ?
      result.suggestions : [];
    var selection = automaticSuggestionCandidates(suggestions);
    var applied = 0;
    var skipped = selection.skipped;
    var applicable = selection.candidates.filter(function (suggestion) {
      return suggestionAvailability(form, suggestion).available;
    });
    var previousBatch = resumeAutofillBatch;
    var batch = {
      id: window.crypto.randomUUID(),
      mutations: [],
      source: sourceLabel,
      editedElements: new Set()
    };
    if (applicable.length) {
      if (previousBatch) {
        clearResumeDraftMarks();
        resumeAutofillBatch = null;
      }
      hideResumeAutofillSummary();
      selection.candidates.forEach(function (suggestion) {
        var mutation = applyResumeSuggestion(
          form, suggestion, batch.id, sourceLabel
        );
        if (mutation) {
          batch.mutations.push(mutation);
          applied += 1;
        } else {
          skipped += 1;
        }
      });
    } else {
      skipped += selection.candidates.length;
    }
    if (applied) {
      resumeAutofillBatch = batch;
      hidePendingReview(
        "Résumé values changed the form. Review the updated draft before saving."
      );
      refreshDirtyState(form);
    }
    var appliedGroups = new Set(batch.mutations.map(function (mutation) {
      return mutation.field_path;
    })).size;
    if (applied || !previousBatch) {
      showResumeAutofillSummary(
        sourceLabel, result, applied, skipped, operation || "refill", appliedGroups
      );
    }
    return {
      result: result,
      applied: applied,
      applied_groups: appliedGroups,
      skipped: skipped,
      stale: false
    };
  }

  function clearResumeDraftMarkForEdit(target) {
    if (!target || !target.closest) { return; }
    var marked = target.closest("[data-resume-autofill-batch]");
    if (!marked) { return; }
    if (
      resumeAutofillBatch &&
      marked.dataset.resumeAutofillBatch === resumeAutofillBatch.id
    ) {
      resumeAutofillBatch.editedElements.add(marked);
    }
    clearResumeDraftDecoration(marked);
  }

  function undoResumeAutofill(form) {
    var batch = resumeAutofillBatch;
    if (!batch) { return; }
    var restored = 0;
    var preservedElements = new Set();
    batch.mutations.slice().reverse().forEach(function (mutation) {
      if (!mutation.element || !mutation.element.isConnected) { return; }
      if (batch.editedElements.has(mutation.element)) {
        preservedElements.add(mutation.element);
        return;
      }
      if (mutation.kind === "value") {
        if (mutation.element.value !== mutation.after) {
          preservedElements.add(mutation.element);
          return;
        }
        mutation.element.value = mutation.before;
        restored += 1;
        return;
      }
      if (mutation.kind === "node") {
        if (repeatItemState(mutation.element) !== mutation.after) {
          preservedElements.add(mutation.element);
          return;
        }
        mutation.element.remove();
        restored += 1;
      }
    });
    clearResumeDraftMarks();
    resumeAutofillBatch = null;
    hideResumeAutofillSummary();
    hidePendingReview();
    refreshDirtyState(form);
    var preserved = preservedElements.size;
    feedback(
      restored + " unchanged résumé addition" + (restored === 1 ? " was" : "s were") +
      " removed" + (preserved ? "; " + preserved + " manually edited value" +
      (preserved === 1 ? " was" : "s were") + " preserved" : "") + ".",
      "info",
      true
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
        var resumeGeneration = versionForm.dataset.documentKind === "resume" ?
          beginResumeAutofillOperation() : null;
        submit.disabled = true;
        var version;
        try {
          var upload = new FormData();
          upload.append("file", fileInput.files[0]);
          version = await api("/api/application-documents/" +
            encodeURIComponent(versionForm.dataset.documentId) + "/versions", {
              method: "POST", body: upload
            });
        } catch (error) {
          submit.disabled = false;
          feedback(error.message, "error");
          return;
        }
        var successMessage = "Document version imported. Your unsaved profile values were preserved.";
        if (version.kind === "resume") {
          var sourceLabel = (version.label || "Résumé") + " · v" + version.version_number;
          try {
            var outcome = await autofillResumeDraft(
              form, version, sourceLabel, "import", resumeGeneration
            );
            if (outcome.stale) {
              successMessage = "Résumé version imported; its draft extraction was superseded and left the current draft unchanged.";
            } else if (outcome.result.status !== "ready") {
              successMessage = "Résumé version imported, but local extraction stopped safely (" +
                safeReason(outcome.result.reason_code || "unsupported resume") + ").";
            } else {
              successMessage = outcome.applied ?
                "Résumé version imported and empty profile fields were added to the unsaved draft." :
                "Résumé version imported; no existing profile value was replaced.";
            }
          } catch (error) {
            successMessage = "Résumé version imported, but local draft extraction failed safely: " + error.message;
          }
        }
        await refreshAfterDocumentMutation(form, successMessage, function () {
          versionForm.reset();
          submit.disabled = false;
        });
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

    root.querySelectorAll("[data-resume-autofill]").forEach(function (button) {
      if (button.dataset.jobifyBound === "true") { return; }
      button.dataset.jobifyBound = "true";
      button.addEventListener("click", async function () {
        button.disabled = true;
        try {
          var outcome = await autofillResumeDraft(form, {
            document_id: button.dataset.documentId,
            id: button.dataset.documentVersionId
          }, button.dataset.documentVersionLabel || "Selected résumé", "refill");
          feedback(
            outcome.stale ?
              "This résumé operation was superseded; the current draft was left unchanged." :
            outcome.result.status !== "ready" ?
              "Local résumé extraction stopped safely (" +
                safeReason(outcome.result.reason_code || "unsupported resume") + ")." :
            outcome.applied ?
              outcome.applied_groups + " profile area" +
                (outcome.applied_groups === 1 ? " was" : "s were") +
                " filled from the résumé." :
              "The résumé had no new unambiguous values for the current draft.",
            "info"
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
      syncEligibilityRowLabels(form);
      captureInitialRepeatSections(form);
      try { initialRevision = payloadFrom(form); } catch (_error) { initialRevision = null; }
      renderEditorState();
      document.querySelectorAll("[data-add-repeat]").forEach(function (button) {
        button.addEventListener("click", function () {
          if (profileSaveInFlight) { return; }
          var name = button.dataset.addRepeat;
          var template = document.getElementById("profile-template-" + name);
          var list = document.querySelector('[data-repeat-list="' + name + '"]');
          if (!template || !list) { return; }
          var clone = template.content.cloneNode(true);
          list.appendChild(clone);
          if (name === "employment") { syncEmploymentCurrent(list.lastElementChild); }
          if (name === "eligibility_countries") {
            syncEligibilityRowLabels(form);
          }
          hidePendingReview("The form changed after review. Review the updated values again before saving.");
          refreshDirtyState(form);
          var first = list.lastElementChild.querySelector("input, select, textarea");
          if (first) { first.focus(); }
        });
      });
      form.addEventListener("click", function (event) {
        if (profileSaveInFlight) { return; }
        var remove = event.target.closest("[data-remove-repeat]");
        if (!remove) { return; }
        var item = remove.closest("[data-repeat-item]");
        if (item) {
          var list = item.parentElement;
          var nextItem = item.nextElementSibling;
          var previousItem = item.previousElementSibling;
          var repeatName = list ? list.dataset.repeatList : "";
          item.remove();
          if (repeatName === "eligibility_countries") {
            syncEligibilityRowLabels(form);
          }
          hidePendingReview("The form changed after review. Review the updated values again before saving.");
          refreshDirtyState(form);
          var focusItem = nextItem || previousItem;
          var focusTarget = focusItem ?
            focusItem.querySelector("input, select, textarea, button") : null;
          if (!focusTarget && repeatName) {
            focusTarget = document.querySelector(
              '[data-add-repeat="' + repeatName + '"]'
            );
          }
          if (focusTarget) { focusTarget.focus(); }
        }
      });
      var onFormChange = function (event) {
        if (profileSaveInFlight) { return; }
        clearResumeDraftMarkForEdit(event.target);
        if (event.target.matches('[data-field="current"]')) {
          syncEmploymentCurrent(event.target.closest("[data-repeat-item]"));
        }
        hidePendingReview("The form changed after review. Review the updated values again before saving.");
        refreshDirtyState(form);
      };
      form.addEventListener("input", onFormChange);
      form.addEventListener("change", onFormChange);
      form.addEventListener("reset", function (event) {
        if (profileSaveInFlight) {
          event.preventDefault();
          return;
        }
        resumeAutofillGeneration += 1;
        resumeAutofillBatch = null;
        hideResumeAutofillSummary();
        clearResumeDraftMarks();
        hidePendingReview();
        window.setTimeout(function () {
          restoreInitialRepeatSections(form);
          syncAllEmploymentCurrent(form);
          syncEligibilityRowLabels(form);
          refreshDirtyState(form);
          feedback("Unsaved profile changes were reset to the loaded revision.", "info");
        }, 0);
      });
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        if (profileSaveInFlight || activeProfileValidation !== null) { return; }
        var validationGeneration = ++profileReviewGeneration;
        setReviewValidationBusy(form, validationGeneration);
        try {
          var payload = payloadFrom(form);
          var submittedDraft = JSON.stringify(payload);
          var validated = await api("/api/application-profile/revisions/validate", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
              facts: payload.facts,
              sensitive_facts: payload.sensitive_facts
            })
          });
          var currentDraft;
          try {
            currentDraft = JSON.stringify(payloadFrom(form));
          } catch (_error) {
            currentDraft = null;
          }
          if (validationGeneration !== profileReviewGeneration) {
            if (!pendingRevision) {
              feedback(
                currentDraft !== submittedDraft ?
                  "The profile changed while validation was running. Review the current draft again." :
                  "Another profile or résumé action superseded this validation. Review the current draft again.",
                "info"
              );
            }
            return;
          }
          if (currentDraft !== submittedDraft) {
            hidePendingReview();
            feedback(
              "The profile changed while validation was running. Review the current draft again.",
              "info"
            );
            return;
          }
          showReview(payload, validated);
          feedback("Your profile changes are ready to review.", "info");
        } catch (error) {
          if (validationGeneration !== profileReviewGeneration) { return; }
          feedback(error.message, "error", true);
        } finally {
          finishReviewValidation(form, validationGeneration);
        }
      });
    }

    var confirm = document.getElementById("profile-confirm-save");
    if (confirm) {
      confirm.addEventListener("click", async function () {
        if (!pendingRevision || profileSaveInFlight) { return; }
        var reviewedRevision = pendingRevision;
        confirm.disabled = true;
        setProfileSaving(true);
        feedback("Saving the approved profile…", "info", true, true);
        try {
          await api("/api/application-profile/revisions", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(Object.assign({}, reviewedRevision, {
              expected_state_revision: Number(form.dataset.stateRevision || "0")
            }))
          });
          formIsDirty = false;
          pendingRevision = null;
          renderEditorState();
          window.location.reload();
        } catch (error) {
          setProfileSaving(false);
          confirm.disabled = !pendingRevision;
          feedback(error.message, "error");
          var review = document.getElementById("profile-review");
          if (review) {
            review.scrollIntoView({block: "start"});
            review.focus({preventScroll: true});
          }
        }
      });
    }

    var cancel = document.getElementById("profile-cancel-review");
    if (cancel) {
      cancel.addEventListener("click", function () {
        if (profileSaveInFlight) { return; }
        hidePendingReview();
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
        var kind = text(documentForm, "kind");
        var resumeGeneration = kind === "resume" ? beginResumeAutofillOperation() : null;
        submit.disabled = true;
        var created;
        try {
          created = await api("/api/application-documents", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
              kind: kind,
              label: text(documentForm, "label")
            })
          });
        } catch (error) {
          submit.disabled = false;
          feedback(error.message, "error");
          return;
        }
        var version;
        try {
          var upload = new FormData();
          upload.append("file", documentForm.elements.namedItem("file").files[0]);
          version = await api("/api/application-documents/" + encodeURIComponent(created.id) + "/versions", {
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
        var successMessage = "Document imported. Your unsaved profile values were preserved.";
        if (version.kind === "resume") {
          var sourceLabel = (version.label || text(documentForm, "label") || "Résumé") +
            " · v" + version.version_number;
          try {
            var outcome = await autofillResumeDraft(
              form, version, sourceLabel, "import", resumeGeneration
            );
            if (outcome.stale) {
              successMessage = "Résumé imported; its draft extraction was superseded and left the current draft unchanged.";
            } else if (outcome.result.status !== "ready") {
              successMessage = "Résumé imported, but local extraction stopped safely (" +
                safeReason(outcome.result.reason_code || "unsupported resume") + ").";
            } else {
              successMessage = outcome.applied ?
                "Résumé imported and safe empty profile fields were added to the unsaved draft." :
                "Résumé imported; no existing profile value was replaced.";
            }
          } catch (error) {
            successMessage = "Résumé imported, but local draft extraction failed safely: " + error.message;
          }
        }
        await refreshAfterDocumentMutation(
          form,
          successMessage,
          function () {
            documentForm.reset();
            submit.disabled = false;
          }
        );
      });
    }

    var documentList = document.getElementById("application-document-list");
    if (documentList && form) { bindDocumentListControls(documentList, form); }

    var autofillUndo = document.getElementById("resume-autofill-undo");
    if (autofillUndo && form) {
      autofillUndo.addEventListener("click", function () {
        undoResumeAutofill(form);
      });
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
