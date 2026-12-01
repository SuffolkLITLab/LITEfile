(function() {
    // New files are checked on this page, so come back to them after a change.
    const reloadAtChecks = () => {
        window.history.replaceState(window.history.state, "", "#document-checks");
        window.location.reload();
    };
    document.getElementById("document-checks")?.addEventListener("document-checks:change", reloadAtChecks);

    const problemWith = (input) => {
        const limits = window.UploadLimits;
        return limits?.uploadProblem(input.files, limits.limitsFrom(input)) || "";
    };
    document.querySelectorAll('input[type="file"][name="document"]').forEach((input) => {
        const error = document.getElementById(input.getAttribute("aria-describedby"));
        input.addEventListener("change", () => {
            const problem = problemWith(input);
            error.textContent = problem;
            if (problem) input.value = "";
        });
    });

    const form = document.getElementById("checklist-upload-form");
    if (!form) return;
    const state = document.getElementById("checklist-upload-state");
    const errorBox = document.getElementById("checklist-upload-error");

    const confirm = document.querySelector('#checklist-confirm-form button[type="submit"]');
    const needsChecks = confirm.disabled;
    const disclosure = document.getElementById("missing-document-state");
    let uploading = false;
    const inputs = Array.from(document.querySelectorAll('input[type="file"]'));

    const pending = document.getElementById("attachment-pending");

    function updateContinue() {
        const selected = inputs.some(input => input.files.length > 0);
        pending.hidden = !selected || uploading;
        confirm.disabled = needsChecks || uploading || selected;
        if (selected) confirm.setAttribute("aria-describedby", pending.id);
        else if (needsChecks) confirm.setAttribute("aria-describedby", "checks-pending");
        else confirm.removeAttribute("aria-describedby");
    }
    inputs.forEach(input => input.addEventListener("change", updateContinue));
    disclosure.querySelector("summary").addEventListener("click", event => {
        if (uploading) event.preventDefault();
    });
    disclosure.addEventListener("toggle", () => {
        if (!disclosure.open) {
            form.reset();
            errorBox.hidden = true;
        }
        updateContinue();
    });

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const problem = problemWith(form.querySelector('input[type="file"]'));
        if (problem) {
            errorBox.textContent = problem;
            errorBox.hidden = false;
            return;
        }
        uploading = true;
        updateContinue();
        state.hidden = false;
        errorBox.hidden = true;
        const button = form.querySelector('button[type="submit"]');
        button.disabled = true;
        try {
            const response = await fetch(window.location.href, {
                method: "POST",
                body: new FormData(form),
                headers: {
                    "X-CSRFToken": apiUtils.getCSRFToken()
                },
            });
            if (response.redirected) {
                window.location.assign(response.url);
                return;
            }
            const result = await response.json();
            if (!response.ok || !result.success) throw new Error(result.error || "Could not add documents.");
            reloadAtChecks();
        } catch (error) {
            uploading = false;
            updateContinue();
            state.hidden = true;
            errorBox.textContent = error.message;
            errorBox.hidden = false;
            button.disabled = false;
        }
    });
})();