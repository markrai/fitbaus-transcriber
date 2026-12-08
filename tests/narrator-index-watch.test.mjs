import test from "node:test";
import assert from "node:assert/strict";
import {IndexWatch} from "../transcriber/workbench/web/narrator-index.mjs";

test("one immediate check and three bounded retries", () => {
    const watch = new IndexWatch();
    watch.select("book");
    assert.equal(watch.take(0, false), null);
    const first = watch.take(0, true);
    assert.equal(watch.take(1, true), null);
    watch.settle(first, "not_indexed", 10);
    assert.equal(watch.take(5009, true), null);
    const second = watch.take(5010, true);
    watch.settle(second, "incomplete", 5020);
    assert.equal(watch.take(20019, true), null);
    const third = watch.take(20020, true);
    watch.settle(third, "unavailable", 20030);
    const fourth = watch.take(50030, true);
    assert.ok(fourth);
    watch.settle(fourth, "not_indexed", 50040);
    assert.equal(watch.take(1000000, true), null);
    assert.equal(watch.attempts, 4);
});

test("confirmed or terminal responses stop polling", () => {
    for (const state of ["indexed", "indexed_audio_only", "conflict", "configuration_mismatch", "not_configured", "sign_in", "invalid"]) {
        const watch = new IndexWatch();
        watch.select("book");
        watch.settle(watch.take(0, true), state, 1);
        assert.equal(watch.take(1000000, true), null, state);
    }
});

test("authentication changes invalidate outstanding observations", () => {
    const watch = new IndexWatch();
    watch.select("book");
    const old = watch.take(0, true);
    watch.restart();
    const current = watch.take(1, true);
    watch.settle(old, "indexed", 2);
    assert.equal(watch.pending, true);
    watch.settle(current, "indexed", 3);
    assert.equal(watch.take(1000000, true), null);
});

test("a new delivery has its own retry budget", () => {
    const watch = new IndexWatch();
    watch.select("first");
    const old = watch.take(0, true);
    watch.select("second");
    const current = watch.take(1, true);
    watch.settle(old, "indexed", 2);
    assert.equal(watch.pending, true);
    assert.equal(current.key, "second");
    watch.select("second");
    assert.equal(watch.take(3, true), null);
    watch.settle(current, "indexed", 4);
    assert.equal(watch.attempts, 1);
});
