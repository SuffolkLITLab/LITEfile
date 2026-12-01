/*
 * Check chosen files against LITEfile's upload limits before anything is sent.
 * The limits come from data attributes on the file input; the server checks them
 * again. A court's own limits are applied later, when the court is known.
 */
(function() {
    const megabytes = (bytes) => Math.floor(bytes / (1024 * 1024));
    const translate = (text) => (typeof gettext === "function" ? gettext(text) : text);
    const fill = (text, values) => translate(text).replace(/\{(\w+)\}/g, (_match, key) => values[key]);

    function limitsFrom(input) {
        const data = input?.dataset || {};
        return {
            fileBytes: Number(data.maxFileBytes) || 0,
            batchBytes: Number(data.maxBatchBytes) || 0,
            files: Number(data.maxFiles) || 0
        };
    }

    // The first limit these files break, in words for the filer, or "".
    function uploadProblem(files, limits) {
        const list = Array.from(files);
        const large = limits.fileBytes && list.find((file) => file.size > limits.fileBytes);
        if (large) {
            return fill("{name} is larger than {size} MB. Compress or split it, then choose it again.", {
                name: large.name,
                size: megabytes(limits.fileBytes)
            });
        }
        if (limits.files && list.length > limits.files) {
            return fill("Choose up to {count} files at a time. You can add more after these are ready.", {
                count: limits.files
            });
        }
        const total = list.reduce((sum, file) => sum + file.size, 0);
        if (limits.batchBytes && total > limits.batchBytes) {
            return fill("Choose up to {size} MB at a time. You can add more after these are ready.", {
                size: megabytes(limits.batchBytes)
            });
        }
        return "";
    }

    const api = {
        limitsFrom,
        uploadProblem
    };
    if (typeof module !== "undefined" && module.exports) module.exports = api;
    if (typeof window !== "undefined") window.UploadLimits = api;
})();