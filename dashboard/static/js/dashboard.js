(function () {
  "use strict";

  function cookie(name) {
    var prefix = name + "=";
    return document.cookie.split(";").map(function (part) {
      return part.trim();
    }).filter(function (part) {
      return part.indexOf(prefix) === 0;
    }).map(function (part) {
      return part.slice(prefix.length);
    })[0] || "";
  }

  document.addEventListener("DOMContentLoaded", function () {
    var toggle = document.querySelector("[data-mobile-nav-toggle]");
    var sidebar = document.getElementById("sidebar");
    if (toggle && sidebar) {
      toggle.addEventListener("click", function () {
        var hidden = sidebar.classList.toggle("hidden");
        toggle.setAttribute("aria-expanded", hidden ? "false" : "true");
      });
    }

    document.querySelectorAll("[data-job-selection-form]").forEach(function (form) {
      var selectionStatus = form.querySelector("[data-selection-feedback]");
      var markSelectionChanged = function () {
        if (selectionStatus) {
          selectionStatus.textContent = "Selection changed — save to use these choices.";
        }
      };
      form.addEventListener("input", markSelectionChanged);
      form.addEventListener("change", markSelectionChanged);
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        var submit = form.querySelector("button[type=submit]");
        var status = selectionStatus;
        var value = function (name) {
          var field = form.elements.namedItem(name);
          return field && field.value ? field.value : null;
        };
        submit.disabled = true;
        try {
          var response = await window.JobifyDashboard.fetch(
            "/api/jobs/" + encodeURIComponent(form.dataset.jobId) + "/application-selection",
            {
              method: "PUT",
              headers: {"Content-Type": "application/json"},
              body: JSON.stringify({
                profile_revision_id: value("profile_revision_id"),
                application_country: value("application_country"),
                resume_document_version_id: value("resume_document_version_id"),
                cover_letter_document_version_id: value("cover_letter_document_version_id"),
                expected_revision: Number(form.dataset.selectionRevision || "0")
              })
            }
          );
          var data = await response.json();
          if (!response.ok) { throw new Error(data.detail || "Selection could not be saved."); }
          form.dataset.selectionRevision = String(data.revision);
          if (status) { status.textContent = "Job-specific selection saved."; }
        } catch (error) {
          if (status) { status.textContent = error.message; }
        } finally {
          submit.disabled = false;
        }
      });
    });

    document.querySelectorAll("[data-confirm-applied-form]").forEach(function (form) {
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        var checkbox = form.elements.namedItem("confirmed");
        var submit = form.querySelector("button[type=submit]");
        var status = form.querySelector("[data-confirm-feedback]");
        if (!checkbox.checked) {
          status.textContent = "Confirm that you personally submitted the employer form.";
          checkbox.focus();
          return;
        }
        submit.disabled = true;
        try {
          var response = await window.JobifyDashboard.fetch(
            "/api/jobs/" + encodeURIComponent(form.dataset.jobId) + "/confirm-applied",
            {
              method: "POST",
              headers: {"Content-Type": "application/json"},
              body: JSON.stringify({
                confirmed: true,
                idempotency_key: window.crypto.randomUUID()
              })
            }
          );
          var data = await response.json();
          if (!response.ok) { throw new Error(data.detail || "Confirmation could not be saved."); }
          window.location.reload();
        } catch (error) {
          status.textContent = error.message;
          submit.disabled = false;
        }
      });
    });
  });

  // HTMX mutations use the same double-submit token as local fetch calls.
  document.addEventListener("htmx:configRequest", function (event) {
    var token = cookie("jobify_csrf");
    if (token) {
      event.detail.headers["X-CSRF-Token"] = token;
    }
  });

  window.JobifyDashboard = {
    csrfToken: function () { return cookie("jobify_csrf"); },
    fetch: function (url, options) {
      var settings = options || {};
      var headers = new Headers(settings.headers || {});
      var token = cookie("jobify_csrf");
      if (token) {
        headers.set("X-CSRF-Token", token);
      }
      settings.headers = headers;
      settings.credentials = "same-origin";
      return window.fetch(url, settings);
    }
  };
}());
