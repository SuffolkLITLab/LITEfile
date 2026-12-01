(function() {
    function extractionPollDelay(attempt, waitSeconds, random = Math.random) {
        // Start promptly, then spread long waits across a bounded interval.
        // Never schedule past the server's manual-entry deadline.
        const delay = attempt === 0 ? 2500 : Math.min(10000, 2500 * 1.5 ** Math.min(attempt, 4)) * (0.8 + 0.2 * random());
        return waitSeconds > 0 ? Math.min(delay, waitSeconds * 1000) : delay;
    }

    if (typeof module !== "undefined" && module.exports) {
        module.exports = {
            extractionPollDelay
        };
    }
    if (typeof document === "undefined") return;

    const form = document.getElementById("document-upload-form");
    if (!form) return;

    const input = document.getElementById("documents-input");
    const dropZone = document.getElementById("document-drop-zone");
    const uploadButton = document.getElementById("upload-button");
    const state = document.getElementById("upload-state");
    const stateTitle = document.getElementById("upload-state-title");
    const stateDetail = document.getElementById("upload-state-detail");
    const errorBox = document.getElementById("upload-error");
    const pendingSection = document.getElementById("pending-files");
    const pendingList = document.getElementById("pending-file-list");
    const pendingCount = document.getElementById("pending-file-count");
    const continueButton = document.getElementById("continue-to-analysis");
    const aiOptOut = document.getElementById("ai-opt-out");
    const aiNoteOn = document.getElementById("ai-note-on");
    const aiNoteOff = document.getElementById("ai-note-off");
    const aiExplainer = document.getElementById("ai-explainer");
    const aiExplainerContent = document.getElementById("ai-explainer-content");
    const aiRemember = document.getElementById("ai-remember");
    const aiRememberChoice = document.getElementById("ai-remember-choice");
    const selectedFiles = new Map();
    const mainDialog = document.getElementById("main-document-dialog");
    const mainChoices = document.getElementById("main-document-choices");
    const mainChoiceForm = document.getElementById("main-document-choice-form");
    const processingDialog = document.getElementById("processing-dialog");
    const processingClose = document.getElementById("processing-close");
    const processingContinue = document.getElementById("processing-continue");
    const processingCancelUpload = document.getElementById("processing-cancel-upload");
    const processingSkipReading = document.getElementById("processing-skip-reading");
    let uploadAbort = null;
    let uploadCancelled = false;
    const PHASES = ["uploading", "preparing", "reading", "ready"];
    const STEP_STATES = {
        done: "Done",
        active: "In progress",
        failed: "Needs attention",
        waiting: "Not started"
    };
    // An upload ends in a page refresh, so remember for this tab that one was
    // started; the window can then say "ready" for an upload that never needs
    // reading (a supporting document) instead of silently disappearing.
    const progressKey = `litefile-upload-progress:${new URL(window.location.href).searchParams.get("draft") || "current"}`;

    function rememberUpload(reading) {
        try {
            window.sessionStorage?.setItem(progressKey, JSON.stringify({
                reading
            }));
        } catch {
            // Storage can be unavailable; the window then only follows this page.
        }
    }

    function recalledUpload() {
        try {
            return JSON.parse(window.sessionStorage?.getItem(progressKey) || "null");
        } catch {
            return null;
        }
    }

    function forgetUpload() {
        try {
            window.sessionStorage?.removeItem(progressKey);
        } catch {
            // Nothing to forget.
        }
    }

    function processingPhase() {
        return processingDialog?.dataset.phase || "";
    }

    // The window stays up while anything is still running. Only a finished,
    // failed or overdue job lets the filer dismiss it.
    function processingClosable() {
        const phase = processingPhase();
        return phase === "ready" || phase === "failed" || (phase === "reading" && waitOver);
    }

    function refreshProcessingActions() {
        if (!processingDialog) return;
        if (processingClose) processingClose.hidden = !processingClosable();
        if (processingContinue) {
            const show = processingPhase() !== "failed" && canContinue();
            processingContinue.hidden = !show;
            if (show) processingContinue.setAttribute("href", continueButton.dataset.continueUrl);
        }
        if (processingCancelUpload) processingCancelUpload.hidden = processingPhase() !== "uploading" || uploadCancelled;
        // Once Confirm information is offered, skipping adds nothing.
        if (processingSkipReading) processingSkipReading.hidden = processingPhase() !== "reading" || canContinue();
        const actions = document.getElementById("processing-actions");
        if (actions) {
            actions.hidden = [processingClose, processingContinue, processingCancelUpload, processingSkipReading]
                .every((button) => !button || button.hidden);
        }
    }

    function setProcessingPhase(phase, {
        reading = true
    } = {}) {
        if (!processingDialog) return;
        processingDialog.dataset.phase = phase;
        const current = phase === "failed" ? PHASES.indexOf("preparing") : PHASES.indexOf(phase);
        (processingDialog.querySelectorAll?.(".processing-steps li") || []).forEach((step) => {
            const index = PHASES.indexOf(step.dataset.step);
            let stepState = "waiting";
            if (index < current) stepState = "done";
            else if (index === current) stepState = phase === "failed" ? "failed" : "active";
            step.dataset.state = stepState;
            if (step.dataset.step === "reading") step.hidden = !reading && phase !== "reading";
            const label = step.querySelector(".processing-steps__state");
            if (label) label.textContent = STEP_STATES[stepState];
            if (stepState === "active") step.setAttribute("aria-current", "step");
            else step.removeAttribute("aria-current");
        });
        // Ready is the end: nothing to reopen after another refresh.
        if (phase === "ready" && !uploading) forgetUpload();
        refreshProcessingActions();
        if (!processingDialog.open) processingDialog.showModal?.();
    }

    function closeProcessing() {
        if (processingDialog?.open) processingDialog.close();
    }

    processingDialog?.addEventListener("cancel", (event) => {
        if (!processingClosable()) event.preventDefault();
    });
    processingClose?.addEventListener("click", closeProcessing);
    // Stop sending. Files that already arrived are found by the upload's
    // token, and the window then offers to cancel their preparation instead.
    processingCancelUpload?.addEventListener("click", () => {
        uploadCancelled = true;
        stateDetail.textContent = "Cancelling your upload…";
        refreshProcessingActions();
        uploadAbort?.abort();
    });
    processingSkipReading?.addEventListener("click", async () => {
        processingSkipReading.disabled = true;
        const body = new FormData();
        body.append("action", "skip_reading");
        body.append("csrfmiddlewaretoken", apiUtils.getCSRFToken());
        try {
            await documentRequests.json(window.location.href, "We could not stop reading your document. Try again.", {
                method: "POST",
                body
            });
            forgetUpload();
            window.location.href = continueButton.dataset.continueUrl;
        } catch (error) {
            stateDetail.textContent = error.message;
            processingSkipReading.disabled = false;
        }
    });
    let mainFileKey = null;
    let nextSelectionId = 0;
    let uploading = false;
    let uploadBlocked = false;
    const hasLead = form.dataset.hasLead === "true";
    let analysisReady = hasLead && form.dataset.extractionPending !== "true";
    // After the server's wait limit the filer may go on without the analysis.
    let waitOver = hasLead && form.dataset.waitSeconds === "0";
    // The analysis status the panel shows whenever no upload is in progress.
    let analysisTitle = stateTitle.textContent;
    let analysisDetail = stateDetail.textContent;
    const initialAnalysisDetail = analysisDetail;
    const manualEntryMessage = "This is taking longer than usual. You can continue and enter the case details yourself.";
    const uploadUnknown = "We could not confirm your upload. Reopen this filing from My drafts and check your files before uploading again.";

    function showError(message) {
        errorBox.textContent = message;
        errorBox.hidden = false;
    }

    function updateUploadButton() {
        uploadButton.disabled = uploading || uploadBlocked || selectedFiles.size === 0;
    }

    let savingChoice = false;
    let failedChoiceAction = "";

    function canContinue() {
        return !savingChoice && !failedChoiceAction && !uploading && (analysisReady || waitOver);
    }

    function showAnalysisStatus(title, detail) {
        analysisTitle = title;
        analysisDetail = detail;
        if (uploading) return;
        stateTitle.textContent = title;
        stateDetail.textContent = detail;
    }

    function endWait() {
        if (waitOver) return;
        waitOver = true;
        updateContinue();
        if (!analysisReady) {
            showAnalysisStatus(analysisTitle, manualEntryMessage);
        }
    }

    function updateContinue() {
        const disabled = !canContinue();
        continueButton.classList.toggle("disabled", disabled);
        if (continueButton.tagName === "BUTTON") {
            continueButton.disabled = disabled;
            refreshProcessingActions();
            return;
        }
        if (disabled) {
            continueButton.setAttribute("aria-disabled", "true");
            continueButton.setAttribute("tabindex", "-1");
            continueButton.removeAttribute("href");
        } else {
            continueButton.removeAttribute("aria-disabled");
            continueButton.removeAttribute("tabindex");
            continueButton.setAttribute("href", continueButton.dataset.continueUrl);
        }
        refreshProcessingActions();
    }

    continueButton.addEventListener("click", (event) => {
        if (!canContinue() || form.dataset.awaitingConfirmation === "true") event.preventDefault();
        if (canContinue() && form.dataset.awaitingConfirmation === "true") saveAiPreference("confirm_analysis");
    });
    updateContinue();
    // The server decides when the wait is over; its status checks open
    // Continue. This timer only matters if those checks keep failing, so a
    // broken connection cannot hold the filer here.
    let waitTimerDone = false;
    if (hasLead && !waitOver) {
        window.setTimeout(() => {
            waitTimerDone = true;
        }, Number(form.dataset.waitSeconds) * 1000);
    }
    // Merely opening preferences never changes the account default. Include
    // it only after the filer changes an AI setting during this page load.
    let aiChoiceTouched = false;

    function aiIsOff() {
        return Boolean(aiOptOut && aiOptOut.checked);
    }

    if (aiExplainer && aiExplainerContent && window.bootstrap) {
        const popover = new window.bootstrap.Popover(aiExplainer, {
            title: aiExplainer.textContent.trim(),
            content: aiExplainerContent.innerHTML,
            html: true,
            trigger: "click",
            placement: "top",
            customClass: "ai-explainer-popover"
        });
        // Bootstrap's click trigger only closes on the trigger itself, which
        // leaves the panel stranded over the page once attention moves on.
        document.addEventListener("click", (event) => {
            const inside = aiExplainer.contains(event.target) || event.target.closest(".ai-explainer-popover");
            if (!inside) popover.hide();
        });
        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape") popover.hide();
        });
    }


    function addAiChoice(body) {
        body.set("ai_opt_out", aiIsOff() ? "yes" : "");
        if (aiChoiceTouched && aiRememberChoice) body.set("remember_ai_choice", aiRememberChoice.checked ? "yes" : "no");
    }

    async function saveAiPreference(action = "ai_preference") {
        if (savingChoice || !aiOptOut) return;
        savingChoice = true;
        failedChoiceAction = "";
        aiOptOut.disabled = true;
        if (aiRememberChoice) aiRememberChoice.disabled = true;
        updateContinue();
        const error = document.getElementById("ai-choice-error");
        error.hidden = true;
        const body = new FormData();
        body.append("action", action);
        addAiChoice(body);
        body.append("csrfmiddlewaretoken", apiUtils.getCSRFToken());
        try {
            const result = await documentRequests.json(
                aiOptOut.dataset.preferenceUrl || window.location.href,
                "We could not save your AI choice. Try again.", {
                    method: "POST",
                    keepalive: true,
                    body
                }
            );
            // The document on file was already read the other way, so the page
            // is showing answers that no longer apply. Reload into the fresh
            // analysis instead of leaving them there.
            if (action === "confirm_analysis") {
                const next = new URL(window.location.href);
                next.searchParams.set("draft", new URL(aiOptOut.dataset.preferenceUrl, next).searchParams.get("draft"));
                next.searchParams.set("continue_after_check", "1");
                window.location.replace(next.href);
                return;
            }
            if (result.reanalyzing) {
                window.location.reload();
                return;
            }
        } catch (failure) {
            failedChoiceAction = action;
            document.getElementById("ai-choice-error-text").textContent = failure.message;
            error.hidden = false;
        }
        savingChoice = false;
        aiOptOut.disabled = false;
        if (aiRememberChoice) aiRememberChoice.disabled = false;
        updateContinue();
    }

    document.getElementById("retry-ai-choice")?.addEventListener("click", () => saveAiPreference(failedChoiceAction));

    if (aiOptOut) {
        aiOptOut.addEventListener("change", () => {
            const optedOut = aiOptOut.checked;
            if (aiNoteOn) aiNoteOn.hidden = optedOut;
            if (aiNoteOff) aiNoteOff.hidden = !optedOut;
            document.querySelectorAll(".processing-steps__reading-ai").forEach((label) => {
                label.hidden = optedOut;
            });
            document.querySelectorAll(".processing-steps__reading-rules").forEach((label) => {
                label.hidden = !optedOut;
            });
            aiChoiceTouched = true;
            if (aiRemember) aiRemember.open = true;
            saveAiPreference();
        });
        aiOptOut.disabled = false;
    }

    // Closing "Replace a document" goes back to adding: a Replace choice the
    // filer can no longer see must not overwrite one of their documents.
    const replaceDocument = document.getElementById("replace-document");
    const replaceDisclosure = document.getElementById("replace-document-disclosure");
    if (replaceDocument && replaceDisclosure) replaceDisclosure.addEventListener("toggle", () => {
        if (!replaceDisclosure.open) replaceDocument.value = "";
    });

    if (aiRememberChoice) {
        aiRememberChoice.addEventListener("change", () => {
            aiChoiceTouched = true;
            saveAiPreference();
        });
        aiRememberChoice.disabled = false;
    }

    function syncFiles() {
        const transfer = new DataTransfer();
        selectedFiles.forEach((file) => transfer.items.add(file));
        input.files = transfer.files;
        updateContinue();
        updateUploadButton();
        pendingSection.hidden = selectedFiles.size === 0;
        pendingCount.textContent = selectedFiles.size;
        pendingList.replaceChildren();
        selectedFiles.forEach((file, key) => {
            const row = document.createElement("div");
            row.className = "pending-file-row";
            const name = document.createElement("span");
            name.textContent = file.name;
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "btn btn-link text-danger pending-file-remove";
            remove.dataset.fileKey = key;
            remove.textContent = "Remove";
            remove.setAttribute("aria-label", `Remove ${file.name}`);
            row.append(name, remove);
            pendingList.append(row);
        });
        const fileCountLabel = selectedFiles.size === 1 ? "file" : "files";
        dropZone.querySelector("strong").textContent = selectedFiles.size ?
            `${selectedFiles.size} ${fileCountLabel} selected` :
            "Choose PDFs or Word documents, or drag them here";
    }

    function askForMainDocument() {
        mainChoices.replaceChildren();
        let number = 0;
        selectedFiles.forEach((file, key) => {
            const label = document.createElement("label");
            const radio = document.createElement("input");
            radio.type = "radio";
            radio.name = "main_file";
            radio.value = key;
            radio.required = true;
            const name = document.createElement("span");
            name.textContent = `${++number}. ${file.name}`;
            label.append(radio, name);
            mainChoices.append(label);
        });
        mainDialog.showModal();
    }

    mainChoiceForm.addEventListener("submit", (event) => {
        event.preventDefault();
        const key = mainChoiceForm.querySelector('input[name="main_file"]:checked')?.value;
        if (!selectedFiles.has(key)) return;
        const mainFile = selectedFiles.get(key);
        selectedFiles.delete(key);
        const ordered = [
            [key, mainFile], ...selectedFiles
        ];
        selectedFiles.clear();
        ordered.forEach(([fileKey, file]) => selectedFiles.set(fileKey, file));
        mainFileKey = key;
        syncFiles();
        mainDialog.close();
        form.requestSubmit();
    });

    function cancelMainChoice() {
        selectedFiles.clear();
        syncFiles();
        mainDialog.close();
    }
    mainDialog.addEventListener("cancel", cancelMainChoice);
    document.getElementById("main-document-cancel").addEventListener("click", cancelMainChoice);

    function addFiles(files) {
        // Each selection is a separate filing document, even if it refers to
        // the same PDF. Removal uses its selection ID, never its filename.
        if (uploading || uploadBlocked || !files.length) return;
        const merged = Array.from(files);
        const limits = window.UploadLimits;
        const problem = limits?.uploadProblem(merged, limits.limitsFrom(input));
        if (problem) {
            // Keep the earlier selection; nothing from this one is sent.
            syncFiles();
            showError(problem);
            return;
        }
        errorBox.hidden = true;
        if (files.length && form.dataset.workerPrewake === "true") {
            const body = new FormData();
            body.append("action", "wake_workers");
            body.append("csrfmiddlewaretoken", apiUtils.getCSRFToken());
            // The upload will independently confirm worker readiness.
            fetch(window.location.href, {
                method: "POST",
                body
            }).catch(() => {});
        }
        selectedFiles.clear();
        mainFileKey = null;
        merged.forEach((file) => selectedFiles.set(String(++nextSelectionId), file));
        syncFiles();
        if (files.length) form.requestSubmit();
    }

    input.addEventListener("change", () => addFiles(input.files));
    ["dragenter", "dragover"].forEach((eventName) => {
        dropZone.addEventListener(eventName, (event) => {
            event.preventDefault();
            dropZone.classList.add("drop-zone--active");
        });
    });
    ["dragleave", "drop"].forEach((eventName) => {
        dropZone.addEventListener(eventName, (event) => {
            event.preventDefault();
            dropZone.classList.remove("drop-zone--active");
        });
    });
    dropZone.addEventListener("drop", (event) => addFiles(event.dataTransfer.files));
    pendingList.addEventListener("click", (event) => {
        const button = event.target.closest(".pending-file-remove");
        if (!button) return;
        selectedFiles.delete(button.dataset.fileKey);
        syncFiles();
    });

    async function checkUpload(body) {
        const statusUrl = new URL(form.dataset.extractionStatusUrl, window.location.href);
        statusUrl.searchParams.set("upload_request_token", body.get("upload_request_token"));
        stateDetail.textContent = "Checking whether your upload was received…";
        return documentRequests.status(statusUrl, uploadUnknown);
    }

    async function handleUploadError(error, body) {
        if (error.kind !== "uncertain") {
            uploadBlocked = error.kind === "reopen";
            return error.message;
        }
        // In async mode the same token can be retried safely even if the first
        // request reaches the queue just after we check for it.
        if (form.dataset.asyncPreparation === "true") {
            try {
                const result = await checkUpload(body);
                if (result.upload_recorded === true) {
                    window.location.reload();
                    return null;
                }
                if (result.upload_recorded === false) {
                    if (uploadCancelled) return "Upload cancelled. Your files are still selected.";
                    return "We could not confirm your upload. Check your selected files and try again.";
                }
            } catch (statusError) {
                if (statusError.kind === "reopen") {
                    uploadBlocked = true;
                    return statusError.message;
                }
            }
        }
        uploadBlocked = true;
        return uploadUnknown;
    }

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (uploading || uploadBlocked || selectedFiles.size === 0) return;
        if (!hasLead && selectedFiles.size > 1 && !selectedFiles.has(mainFileKey)) {
            askForMainDocument();
            return;
        }
        uploading = true;
        uploadCancelled = false;
        uploadAbort = new AbortController();
        updateContinue();
        errorBox.hidden = true;
        state.hidden = false;
        updateUploadButton();
        // Reading starts only after the filer confirms the AI choice.
        rememberUpload(false);
        setProcessingPhase("uploading", {
            reading: false
        });
        stateTitle.textContent = "Uploading your files…";
        stateDetail.textContent = "Keep this page open while we make your PDFs.";

        const body = new FormData(form);
        try {
            const result = await documentRequests.json(window.location.href, uploadUnknown, {
                method: "POST",
                body,
                signal: uploadAbort.signal,
                headers: {
                    "X-CSRFToken": apiUtils.getCSRFToken()
                },
            });
            const pending = result.preparation_pending || result.extraction_pending;
            let nextPhase = "ready";
            if (result.preparation_pending) nextPhase = "preparing";
            else if (result.extraction_pending) nextPhase = "reading";
            setProcessingPhase(nextPhase, {
                reading: result.extraction_pending
            });
            stateTitle.textContent = pending ? "Processing your documents…" : "Your files are uploaded";
            let pendingDetail = "Please wait while we read your document to suggest answers. You can continue when it is ready.";
            if (result.preparation_pending) pendingDetail = "Your files are uploaded. Please wait while we prepare the PDFs.";
            else if (aiIsOff()) pendingDetail = "AI is off. We are looking for form and case numbers.";
            stateDetail.textContent = pending ?
                pendingDetail :
                "";
            const replacement = form.querySelector('[name="replace_document_id"]');
            if (replacement) replacement.value = "";
            window.setTimeout(() => window.location.reload(), 300);
        } catch (error) {
            const message = await handleUploadError(error, body);
            if (message === null) return;
            uploading = false;
            forgetUpload();
            closeProcessing();
            updateContinue();
            // Go back to the first file's analysis status, including any
            // result that arrived while this upload was running.
            state.hidden = form.dataset.extractionPending !== "true";
            stateTitle.textContent = analysisTitle;
            stateDetail.textContent = analysisDetail;
            showError(message);
            uploadButton.hidden = uploadBlocked;
            updateUploadButton();
        }
    });

    document.querySelectorAll(".remove-document").forEach((button) => {
        button.addEventListener("click", async () => {
            if (!window.confirm("Remove this document from your filing?")) return;
            const body = new FormData();
            body.append("action", "remove");
            body.append("document_id", button.dataset.documentId);
            body.append("csrfmiddlewaretoken", apiUtils.getCSRFToken());
            try {
                await documentRequests.json(
                    window.location.href,
                    "We could not confirm the document was removed. Reload this page to check your documents.", {
                        method: "POST",
                        body
                    }
                );
                window.location.reload();
            } catch (error) {
                window.alert(error.message);
            }
        });
    });

    let pollAttempt = 0;
    let previousStatus = null;

    function openConfirmedDraftIfReady() {
        const current = new URL(window.location.href);
        if (!current.searchParams.has("continue_after_check") || !analysisReady || savingChoice || uploading ||
            !continueButton.dataset.continueUrl) return false;
        const next = new URL(continueButton.dataset.continueUrl, current);
        next.searchParams.set("draft", current.searchParams.get("draft"));
        window.location.replace(next.href);
        return true;
    }

    function showPendingAnalysis(result) {
        if (result.wait_seconds === 0) endWait();
        const detail = result.delay_message || (waitOver ? manualEntryMessage : initialAnalysisDetail);
        if (detail !== analysisDetail) showAnalysisStatus(analysisTitle, detail);
    }

    function showCompletedAnalysis(result) {
        let readyTitle = "Document analysis is ready";
        if (result.ai_opted_out) readyTitle = "We finished checking your document";
        // Nothing is reviewed on this page: the details are on the next
        // one, so say where the checking actually happens.
        const nextPageNudge = "Review the information carefully on the next page.";
        showAnalysisStatus(
            result.status === "failed" ? "Your document is ready for manual review" : readyTitle,
            result.total_pages > result.pages_analyzed ?
            `We read the first ${result.pages_analyzed} of ${result.total_pages} pages. ${nextPageNudge}` :
            nextPageNudge
        );
        updateContinue();
        if (!uploading && processingPhase() === "reading") setProcessingPhase("ready");
        const analyzingPill = document.querySelector(".status-pill--analyzing");
        if (analyzingPill) {
            analyzingPill.classList.replace("status-pill--analyzing", "status-pill--ready");
            analyzingPill.innerHTML = '<i class="fa-solid fa-check" aria-hidden="true"></i> Ready';
        }
    }

    async function pollExtraction() {
        if (!form.dataset.extractionStatusUrl || form.dataset.extractionPending !== "true") return;
        try {
            const result = await documentRequests.status(
                form.dataset.extractionStatusUrl,
                "We could not check document analysis. We’ll try again shortly."
            );
            if (!result.ready) {
                showPendingAnalysis(result);
                if (result.status !== previousStatus) pollAttempt = 0;
                previousStatus = result.status;
                window.setTimeout(pollExtraction, extractionPollDelay(pollAttempt++, result.wait_seconds));
                return;
            }

            analysisReady = true;
            if (openConfirmedDraftIfReady()) return;
            showCompletedAnalysis(result);
        } catch (error) {
            showAnalysisStatus(analysisTitle, error.message);
            if (error.kind !== "uncertain") return;
            if (waitTimerDone) endWait();
            window.setTimeout(pollExtraction, extractionPollDelay(pollAttempt++));
        }
    }

    window.UploadProgress = {
        forget: forgetUpload
    };
    // Reopen the window after the refresh that follows each step.
    function reopenProcessing() {
        const recalled = recalledUpload();
        const serverPhase = processingPhase();
        if (serverPhase) {
            setProcessingPhase(serverPhase, {
                reading: recalled?.reading ?? true
            });
        } else if (form.dataset.awaitingConfirmation === "true") {
            forgetUpload();
        } else if (recalled) {
            stateTitle.textContent = "Your documents are ready";
            stateDetail.textContent = hasLead ?
                "Your files are uploaded. Review the information carefully on the next page." :
                "Your files are uploaded.";
            setProcessingPhase("ready", {
                reading: recalled.reading
            });
        }
    }
    if (openConfirmedDraftIfReady()) return;
    reopenProcessing();

    pollExtraction();
})();