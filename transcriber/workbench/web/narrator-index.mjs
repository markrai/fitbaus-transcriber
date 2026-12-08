const DELAYS = [5000, 15000, 30000];
const RETRYABLE = new Set(["not_indexed", "incomplete", "unavailable", "inconclusive", "busy"]);

export class IndexWatch {
    constructor() {
        this.key = null;
        this.revision = 0;
        this.attempts = 0;
        this.due = 0;
        this.pending = false;
        this.finished = false;
    }

    select(key) {
        if (key === this.key) return;
        this.key = key;
        this.restart();
    }

    restart() {
        this.revision++;
        this.attempts = 0;
        this.due = 0;
        this.pending = false;
        this.finished = false;
    }

    take(now, ready) {
        if (!ready || !this.key || this.pending || this.finished || now < this.due) return null;
        this.attempts++;
        this.pending = true;
        return {key: this.key, revision: this.revision};
    }

    settle(ticket, state, now) {
        if (!this.pending || ticket.key !== this.key || ticket.revision !== this.revision) return;
        this.pending = false;
        if (!RETRYABLE.has(state) || this.attempts > DELAYS.length) {
            this.finished = true;
            return;
        }
        this.due = now + DELAYS[this.attempts - 1];
    }
}
