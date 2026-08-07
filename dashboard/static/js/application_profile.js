(function () {
  "use strict";

  var pendingRevision = null;
  var initialRevision = null;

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
    review.scrollIntoView({behavior: "smooth", block: "start"});
  }

  document.addEventListener("DOMContentLoaded", function () {
    var form = document.getElementById("application-profile-form");
    if (form) {
      try { initialRevision = payloadFrom(form); } catch (_error) { initialRevision = null; }
      document.querySelectorAll("[data-add-repeat]").forEach(function (button) {
        button.addEventListener("click", function () {
          var name = button.dataset.addRepeat;
          var template = document.getElementById("profile-template-" + name);
          var list = document.querySelector('[data-repeat-list="' + name + '"]');
          if (!template || !list) { return; }
          var clone = template.content.cloneNode(true);
          list.appendChild(clone);
          var first = list.lastElementChild.querySelector("input, select, textarea");
          if (first) { first.focus(); }
        });
      });
      form.addEventListener("click", function (event) {
        var remove = event.target.closest("[data-remove-repeat]");
        if (!remove) { return; }
        var item = remove.closest("[data-repeat-item]");
        if (item) { item.remove(); }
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
        form.querySelector("input, select, textarea").focus();
      });
    }

    document.querySelectorAll(".profile-activate").forEach(function (button) {
      button.addEventListener("click", async function () {
        button.disabled = true;
        try {
          await api("/api/application-profile/revisions/" + encodeURIComponent(button.dataset.revisionId) + "/activate", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({expected_state_revision: Number(form.dataset.stateRevision || "0")})
          });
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
        try {
          var created = await api("/api/application-documents", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
              kind: text(documentForm, "kind"),
              label: text(documentForm, "label")
            })
          });
          var upload = new FormData();
          upload.append("file", documentForm.elements.namedItem("file").files[0]);
          await api("/api/application-documents/" + encodeURIComponent(created.id) + "/versions", {
            method: "POST", body: upload
          });
          window.location.reload();
        } catch (error) {
          submit.disabled = false;
          feedback(error.message, "error");
        }
      });
    }

    document.querySelectorAll("[data-document-version-form]").forEach(function (versionForm) {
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
          window.location.reload();
        } catch (error) {
          submit.disabled = false;
          feedback(error.message, "error");
        }
      });
    });

    document.querySelectorAll("[data-archive-document]").forEach(function (button) {
      button.addEventListener("click", async function () {
        button.disabled = true;
        try {
          await api("/api/application-documents/" + encodeURIComponent(button.dataset.archiveDocument) + "/archive", {method: "POST"});
          window.location.reload();
        } catch (error) {
          button.disabled = false;
          feedback(error.message, "error");
        }
      });
    });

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
        button.disabled = true;
        try {
          await api("/api/autofill/pairings/" + encodeURIComponent(button.dataset.revokePairing) + "/revoke", {method: "POST"});
          window.location.reload();
        } catch (error) {
          button.disabled = false;
          feedback(error.message, "error");
        }
      });
    });
  });
}());
