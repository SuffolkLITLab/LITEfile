const test = require("node:test");
const assert = require("node:assert/strict");

const {
    limitsFrom,
    uploadProblem
} = require("../efile/static/js/upload-limits.js");

const MB = 1024 * 1024;
const limits = limitsFrom({
    dataset: {
        maxFileBytes: String(25 * MB),
        maxBatchBytes: String(50 * MB),
        maxFiles: "10"
    }
});
const file = (name, size) => ({
    name,
    size
});

test("files exactly at the limits are accepted", () => {
    assert.equal(uploadProblem([file("a.pdf", 25 * MB), file("b.pdf", 25 * MB)], limits), "");
});

test("a file one byte too large is named", () => {
    assert.match(uploadProblem([file("exhibit.pdf", 25 * MB + 1)], limits), /^exhibit\.pdf is larger than 25 MB\./);
});

test("a batch one byte too large is refused", () => {
    const files = [file("a.pdf", 25 * MB), file("b.pdf", 25 * MB), file("c.pdf", 1)];
    assert.match(uploadProblem(files, limits), /^Choose up to 50 MB at a time\./);
});

test("too many files are refused", () => {
    const files = Array.from({
        length: 11
    }, (_value, index) => file(`${index}.pdf`, 1));
    assert.match(uploadProblem(files, limits), /^Choose up to 10 files at a time\./);
});

test("an input without limits accepts anything", () => {
    assert.equal(uploadProblem([file("a.pdf", 100 * MB)], limitsFrom({})), "");
});