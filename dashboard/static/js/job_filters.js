(() => {
    "use strict";

    function initializeFilterMenu(root) {
        const details = root.querySelector("details");
        const summary = root.querySelector("[data-filter-summary]");
        const query = root.querySelector("[data-option-search]");
        const optionLabels = Array.from(root.querySelectorAll("[data-filter-option]"));
        const checkboxes = Array.from(root.querySelectorAll('input[type="checkbox"]'));
        const chips = root.querySelector("[data-selected-chips]");
        const noOptions = root.querySelector("[data-no-options]");
        const facetName = root.dataset.filterLabel || "options";

        function selectedOptions() {
            return checkboxes.filter((checkbox) => checkbox.checked);
        }

        function optionName(checkbox) {
            return checkbox.dataset.optionLabel || checkbox.value;
        }

        function renderChips() {
            chips.replaceChildren();
            for (const checkbox of selectedOptions()) {
                const chip = document.createElement("button");
                chip.type = "button";
                chip.className = "filter-chip";
                chip.dataset.removeValue = checkbox.value;
                chip.setAttribute("aria-label", `Remove ${optionName(checkbox)}`);
                chip.append(document.createTextNode(optionName(checkbox)));
                const close = document.createElement("span");
                close.setAttribute("aria-hidden", "true");
                close.textContent = "×";
                chip.append(close);
                chips.append(chip);
            }
        }

        function renderSummary() {
            const selected = selectedOptions();
            const typed = query.value.trim();
            if (selected.length) {
                summary.textContent = `${selected.length} selected`;
            } else if (typed) {
                summary.textContent = typed;
            } else {
                summary.textContent = `All ${facetName}`;
            }
            renderChips();
        }

        function filterVisibleOptions() {
            const activeTerms = query.value.split(",")
                .map((term) => term.trim().toLowerCase())
                .filter(Boolean);
            let visibleCount = 0;
            for (const label of optionLabels) {
                const visible = !activeTerms.length || activeTerms.some(
                    (term) => label.dataset.optionText.includes(term)
                );
                label.classList.toggle("hidden", !visible);
                if (visible) visibleCount += 1;
            }
            noOptions.classList.toggle("hidden", visibleCount !== 0);
            renderSummary();
        }

        root.addEventListener("change", (event) => {
            if (!event.target.matches('input[type="checkbox"]')) return;
            if (event.target.checked && query.value) query.value = "";
            filterVisibleOptions();
        }, {capture: true});

        query.addEventListener("input", filterVisibleOptions);
        chips.addEventListener("click", (event) => {
            const button = event.target.closest("[data-remove-value]");
            if (!button) return;
            const checkbox = checkboxes.find((item) => item.value === button.dataset.removeValue);
            if (!checkbox) return;
            checkbox.checked = false;
            checkbox.dispatchEvent(new Event("change", {bubbles: true}));
        });
        root.addEventListener("keydown", (event) => {
            if (event.key === "Escape") {
                details.open = false;
                details.querySelector("summary").focus();
            }
        });
        filterVisibleOptions();
    }

    document.addEventListener("DOMContentLoaded", () => {
        document.querySelectorAll("[data-filter-menu]").forEach(initializeFilterMenu);
        document.addEventListener("click", (event) => {
            document.querySelectorAll("details.filter-dropdown[open]").forEach((details) => {
                if (!details.contains(event.target)) details.open = false;
            });
        });
    });
})();
