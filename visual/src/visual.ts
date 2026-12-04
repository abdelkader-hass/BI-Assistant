/*
 * PBI Assistant panel: a chat placed inside a Power BI report.
 * It talks to the PBI Assistant app running on the same PC (http://127.0.0.1:47815), which runs the requests
 * with the built-in agents (on the AI provider and model chosen in the app, or in this panel), exactly like the
 * app's own window. API keys stay in the app: the panel only sees provider names and model ids. The app answers only Power BI Desktop
 * (it checks the calling program), so there is nothing to connect or pair.
 * The report's project folder is detected by the app; the user can type it or pick it with Browse… instead.
 * Only field NAMES placed in the visual are sent, never data values.
 */
"use strict";

import powerbi from "powerbi-visuals-api";
import "./../style/visual.less";

import IVisual = powerbi.extensibility.visual.IVisual;
import IVisualHost = powerbi.extensibility.visual.IVisualHost;
import VisualConstructorOptions = powerbi.extensibility.visual.VisualConstructorOptions;
import VisualUpdateOptions = powerbi.extensibility.visual.VisualUpdateOptions;

// The PBI Assistant app on this same PC (loopback only, so plain http: there is no certificate).
// eslint-disable-next-line powerbi-visuals/no-http-string
const BASE = "http://127.0.0.1:47815";
const RETRY_MS = 5000;

interface Mode { id: string; label: string; prefix: string; hint: string; changes: boolean; emptyOk?: boolean }

const MODES: Mode[] = [
    { id: "ask", label: "Question", prefix: "", hint: "Ask about the tables, measures, pages and visuals of this report…", changes: false },
    { id: "new", label: "New page", prefix: "/newdashboard ", hint: "What the page must show  |  page title (optional)", changes: true },
    { id: "update", label: "Update", prefix: "/update ", hint: "Page, visual or measure  |  what to change", changes: true },
    { id: "check", label: "Check", prefix: "/check ", hint: "Runs the report checks. Optional: a backup folder to compare with", changes: false, emptyOk: true },
    { id: "onboard", label: "Onboard", prefix: "/onboard ", hint: "First-time analysis of the project: writes its documentation (docs folder only)", changes: false, emptyOk: true },
];

interface Item { type: "text" | "step"; html?: string; label?: string; agent?: boolean; state?: string; sub?: string; detail?: string }
interface Snapshot {
    job: string; version: number; done: boolean; ok: boolean; stopped: boolean; error: string;
    status: string; items: Item[]; cost: number; elapsed: number; provider?: string; model?: string;
    tokens?: { input: number; output: number } | null;
    chat?: ChatUsage | null;
}
interface ChatUsage {
    runs: number; cost: number | null; input: number; output: number; unpriced: string[];
    models: { model: string; cost: number | null; input: number; output: number }[];
}

function money(c: number | null): string {
    return c == null ? "no price" : c > 0 && c < 0.01 ? "<$0.01" : `$${c.toFixed(2)}`;
}

function kTok(n: number): string {
    return n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
}
interface Status {
    project?: string; pbip?: string; source?: string; hints?: string[]; ready?: boolean; onboarded?: boolean;
    reports?: { project: string; pbip: string }[]; ambiguous?: boolean;
    provider?: string; providerLabel?: string; model?: string;
}
interface AiModel { id: string; label: string }
interface AiProvider { id: string; label: string; model: string; modelRequired: boolean; models: AiModel[]; problem: string }
interface Providers { active: string; providers: AiProvider[] }
interface Body {
    error?: string; job?: string; conversation?: string;
    path?: string; cancelled?: boolean;
}
interface Reply { status: number; body: Body & Status & Partial<Snapshot> }

// Tags kept from the app's markdown rendering; everything else keeps only its text.
const SAFE_TAGS = new Set(["P", "BR", "HR", "STRONG", "B", "EM", "I", "DEL", "CODE", "PRE", "UL", "OL", "LI",
    "H1", "H2", "H3", "H4", "H5", "H6", "BLOCKQUOTE", "TABLE", "THEAD", "TBODY", "TR", "TH", "TD", "A"]);

function safeCopy(src: Node, dst: Node): void {
    src.childNodes.forEach((n) => {
        if (n.nodeType === Node.TEXT_NODE) {
            dst.appendChild(document.createTextNode(n.textContent || ""));
        } else if (n.nodeType === Node.ELEMENT_NODE) {
            const el = n as Element;
            if (el.tagName === "SCRIPT" || el.tagName === "STYLE") return;
            if (SAFE_TAGS.has(el.tagName)) {
                const out = document.createElement(el.tagName.toLowerCase());
                const href = el.getAttribute("href");
                if (el.tagName === "A" && href && /^https:\/\//i.test(href)) out.setAttribute("href", href);
                safeCopy(el, out);
                dst.appendChild(out);
            } else {
                safeCopy(el, dst);
            }
        }
    });
}

function h<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
}

function sleep(ms: number): Promise<void> {
    return new Promise((r) => setTimeout(r, ms));
}

export class Visual implements IVisual {
    private host: IVisualHost;
    private root: HTMLElement;
    private dot: HTMLElement;
    private projectLabel: HTMLElement;
    private offline: HTMLElement;
    private offlineTitle: HTMLElement;
    private offlineText: HTMLElement;
    private chat: HTMLElement;
    private folderInput: HTMLInputElement;
    private browseBtn: HTMLButtonElement;
    private folderInfo: HTMLElement;
    private providerSelect: HTMLSelectElement;
    private modelSelect: HTMLSelectElement;
    private banner: HTMLElement;
    private log: HTMLElement;
    private confirmBar: HTMLElement;
    private chips: HTMLElement;
    private input: HTMLTextAreaElement;
    private sendBtn: HTMLButtonElement;

    private savedProject = "";          // folder saved in this report ("" = detect it)
    private savedProvider = "";         // AI provider saved in this report ("" = the app's choice)
    private savedModel = "";            // model saved in this report ("" = the app's model for that provider)
    private providers: Providers = { active: "", providers: [] };
    private fields: string[] = [];
    private queries: string[] = [];
    private mode: Mode = MODES[0];
    private conversation = "";
    private jobId = "";
    private connected = false;
    private connecting = false;
    private retryTimer = 0;
    private picking = false;

    constructor(options: VisualConstructorOptions) {
        this.host = options.host;
        this.root = h("div", "pbia");
        options.element.appendChild(this.root);

        // header
        const head = h("div", "pbia-head");
        this.dot = h("span", "pbia-dot");
        const title = h("span", "pbia-title", "PBI Assistant");
        this.projectLabel = h("span", "pbia-project");
        const newBtn = this.iconButton("New chat", "M12 5v14M5 12h14");
        newBtn.onclick = () => this.newChat();
        head.append(this.dot, title, this.projectLabel, newBtn);

        // offline / refused screen
        this.offline = h("div", "pbia-screen pbia-center");
        this.offlineTitle = h("div", "pbia-big");
        this.offlineText = h("p", "pbia-help");
        const retry = h("button", "pbia-btn", "Retry now");
        retry.onclick = () => this.connect();
        this.offline.append(this.offlineTitle, this.offlineText, retry);

        // chat screen
        this.chat = h("div", "pbia-screen pbia-chat");

        const folderBar = h("div", "pbia-folder");
        const folderRow = h("div", "pbia-folder-row");
        this.folderInput = h("input", "pbia-input");
        this.folderInput.placeholder = "Project folder of this report (with the .pbip file)";
        this.folderInput.spellcheck = false;
        this.folderInput.addEventListener("keydown", (e) => {
            e.stopPropagation();
            if (e.key === "Enter") this.setFolder(this.folderInput.value);
        });
        this.folderInput.addEventListener("change", () => this.setFolder(this.folderInput.value));
        this.browseBtn = h("button", "pbia-btn", "Browse…");
        this.browseBtn.title = "Choose the folder in a window of PBI Assistant";
        this.browseBtn.onclick = () => this.browse();
        const detectBtn = this.iconButton("Detect the folder again from Power BI Desktop", "M4 12a8 8 0 1 0 2.3-5.6M4 4v5h5");
        detectBtn.onclick = () => this.setFolder("");
        folderRow.append(this.folderInput, this.browseBtn, detectBtn);
        this.folderInfo = h("div", "pbia-folder-info");
        const aiRow = h("div", "pbia-ai");
        this.providerSelect = h("select", "pbia-ai-provider");
        this.providerSelect.title = "AI provider (set up in PBI Assistant > Settings)";
        this.providerSelect.onchange = () => this.setAi(this.providerSelect.value, "");
        this.modelSelect = h("select", "pbia-ai-model");
        this.modelSelect.title = "Model";
        this.modelSelect.onchange = () => this.setAi(this.savedProvider, this.modelSelect.value);
        aiRow.append(this.providerSelect, this.modelSelect);
        folderBar.append(folderRow, this.folderInfo, aiRow);

        this.banner = h("div", "pbia-banner warn");
        this.banner.hidden = true;

        this.log = h("div", "pbia-log");
        this.log.addEventListener("click", (e) => {
            const a = (e.target as HTMLElement).closest("a");
            if (a) {
                e.preventDefault();
                const href = a.getAttribute("href") || "";
                if (/^https:\/\//i.test(href)) this.host.launchUrl(href);
            }
        });
        this.addWelcome();
        this.confirmBar = h("div", "pbia-confirm");
        this.confirmBar.hidden = true;
        this.chips = h("div", "pbia-chips");
        for (const m of MODES) {
            const c = h("button", "pbia-chip", m.label);
            c.dataset.mode = m.id;
            c.title = m.hint;
            c.onclick = () => this.setMode(m);
            this.chips.appendChild(c);
        }
        const composer = h("div", "pbia-composer");
        this.input = h("textarea", "pbia-text");
        this.input.rows = 2;
        this.input.addEventListener("keydown", (e) => {
            e.stopPropagation();
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                this.onSendClick();
            }
        });
        this.sendBtn = h("button", "pbia-btn pbia-primary pbia-send", "Send");
        this.sendBtn.title = "Send (Ctrl+Enter)";
        this.sendBtn.onclick = () => this.onSendClick();
        composer.append(this.input, this.sendBtn);
        this.chat.append(folderBar, this.banner, this.log, this.confirmBar, this.chips, composer);

        this.root.append(head, this.offline, this.chat);
        this.setMode(MODES[0]);
        this.showOffline("Connecting to PBI Assistant…", "");
        // Let the first update() deliver the saved folder before connecting.
        setTimeout(() => { if (!this.connected) this.connect(); }, 300);
    }

    public update(options: VisualUpdateOptions): void {
        const vp = options.viewport;
        this.root.style.width = `${vp.width}px`;
        this.root.style.height = `${vp.height}px`;

        const dv = options.dataViews && options.dataViews[0];
        const objs = dv?.metadata?.objects?.connection;
        const saved = objs ? String(objs.projectFolder ?? "") : this.savedProject;
        if (objs) {
            this.savedProvider = String(objs.aiProvider ?? "");
            this.savedModel = String(objs.aiModel ?? "");
        }
        const cols = dv?.metadata?.columns || [];
        const queries = cols.map((c) => c.queryName || "").filter((q) => q);
        this.fields = cols.map((c) => c.displayName + (c.queryName ? ` (${c.queryName})` : ""));

        const changed = saved !== this.savedProject || queries.join("|") !== this.queries.join("|");
        this.savedProject = saved;
        this.queries = queries;
        if (changed && this.connected && !this.jobId) this.refreshStatus();
    }

    public getFormattingModel(): powerbi.visuals.FormattingModel {
        return {
            cards: [{
                uid: "pbia_card",
                displayName: "PBI Assistant",
                groups: [{
                    uid: "pbia_group",
                    displayName: "Project",
                    slices: [{
                        uid: "pbia_projectFolder",
                        displayName: "Project folder",
                        control: {
                            type: powerbi.visuals.FormattingComponent.TextInput,
                            properties: {
                                descriptor: { objectName: "connection", propertyName: "projectFolder" },
                                value: this.savedProject,
                                placeholder: "Empty = detected from Power BI Desktop",
                            },
                        },
                    }],
                }],
            }],
        };
    }

    public destroy(): void {
        this.jobId = "";
        window.clearTimeout(this.retryTimer);
    }

    // ---------------------------------------------------------------- connection

    private async call(method: "GET" | "POST", path: string, body?: unknown): Promise<Reply> {
        const headers: Record<string, string> = {};
        if (body !== undefined) headers["Content-Type"] = "application/json";
        const r = await fetch(BASE + path, {
            method, headers, body: body !== undefined ? JSON.stringify(body) : undefined, cache: "no-store",
        });
        let data: unknown = {};
        try { data = await r.json(); } catch { /* empty body */ }
        return { status: r.status, body: data as Reply["body"] };
    }

    private async connect(): Promise<void> {
        if (this.connecting) return;
        this.connecting = true;
        window.clearTimeout(this.retryTimer);
        try {
            await this.call("GET", "/api/health");
        } catch {
            this.setConnected(false);
            this.showOffline("PBI Assistant is not running on this PC",
                "Start PBI Assistant (it can stay in the system tray), and make sure Settings > Power BI report "
                + "panel > Local server is on. This panel reconnects by itself.");
            this.retryTimer = window.setTimeout(() => this.connect(), RETRY_MS);
            this.connecting = false;
            return;
        }
        this.connecting = false;
        await this.refreshStatus();
    }

    private async refreshStatus(): Promise<void> {
        let r: Reply;
        try {
            const pv = await this.call("GET", "/api/providers");
            if (pv.status === 200) this.applyProviders(pv.body as unknown as Providers);
            const q = this.queries.map((x) => "&q=" + encodeURIComponent(x)).join("") + this.aiQuery();
            r = await this.call("GET", "/api/status?project=" + encodeURIComponent(this.savedProject) + q);
        } catch {
            this.connect();
            return;
        }
        if (r.status === 403) {
            this.setConnected(false);
            this.showOffline("Not allowed", r.body?.error || "PBI Assistant refused this panel.");
            return;
        }
        if (r.status !== 200) {
            this.setConnected(false);
            this.showOffline("PBI Assistant answered with an error", r.body?.error || `Error ${r.status}`);
            return;
        }
        this.setConnected(true);
        this.applyStatus(r.body);
        this.offline.hidden = true;
        this.chat.hidden = false;
    }

    private applyStatus(s: Status): void {
        this.projectLabel.textContent = s.pbip ? `· ${s.pbip.replace(/\.pbip$/i, "")}` : "";
        this.projectLabel.title = s.project || "";

        // The folder field shows the saved folder, otherwise the detected one (the default).
        const shown = this.savedProject || (s.ambiguous ? "" : (s.project || ""));
        if (document.activeElement !== this.folderInput) this.folderInput.value = shown;

        let info = "";
        if (this.savedProject) info = "Set in this panel.";
        else if (s.source === "detected") info = "Detected from the report open in Power BI Desktop.";
        else if (s.source === "app" && s.pbip) info = "From the folder chosen in PBI Assistant.";
        if (s.pbip) info += `  Report: ${s.pbip}`;
        this.folderInfo.textContent = info;
        this.folderInfo.classList.toggle("ok", !!s.pbip && !(s.hints || []).length);

        const hints = s.hints || [];
        this.banner.textContent = hints.join(" ");
        this.banner.hidden = !hints.length;

        // A project that was never analysed gets the Onboard mode only; the others appear once it is done.
        const onboarded = !s.pbip || s.onboarded !== false;
        let current: Mode | null = null;
        for (const c of Array.from(this.chips.children) as HTMLElement[]) {
            const show = (c.dataset.mode === "onboard") !== onboarded;
            c.hidden = !show;
            if (show && !current) current = MODES.find((m) => m.id === c.dataset.mode) || null;
        }
        if (!onboarded && s.pbip && !hints.length) {
            this.folderInfo.textContent += "  Not analysed yet: run Onboard first (documentation only, a few minutes).";
        }
        const visible = (this.chips.querySelector(`[data-mode="${this.mode.id}"]`) as HTMLElement | null);
        if (current && (!visible || visible.hidden)) this.setMode(current);
    }

    private setConnected(on: boolean): void {
        this.connected = on;
        this.dot.classList.toggle("on", on);
        this.dot.title = on ? "Connected to PBI Assistant" : "Not connected";
    }

    private showOffline(title: string, text: string): void {
        this.offlineTitle.textContent = title;
        this.offlineText.textContent = text;
        this.offline.hidden = false;
        this.chat.hidden = true;
    }

    // ---------------------------------------------------------------- project folder

    private setFolder(value: string): void {
        const v = (value || "").trim().replace(/^"|"$/g, "");
        if (v === this.savedProject) {
            this.refreshStatus();
            return;
        }
        this.savedProject = v;
        this.host.persistProperties({
            merge: [{ objectName: "connection", selector: null, properties: { projectFolder: v } }],
        });
        this.conversation = "";   // another project: start a new conversation
        this.refreshStatus();
    }

    private async browse(): Promise<void> {
        if (this.picking) return;
        this.picking = true;
        this.browseBtn.disabled = true;
        this.browseBtn.textContent = "Choose in the window…";
        try {
            const r = await this.call("POST", "/api/pick-folder", { start: this.folderInput.value });
            if (r.status !== 200) {
                this.folderInfo.textContent = r.body?.error || `Error ${r.status}`;
            } else if (r.body.path && !r.body.error) {
                this.folderInput.value = r.body.path;
                this.setFolder(r.body.path);
            } else if (r.body.error) {
                this.folderInfo.textContent = r.body.error;
                this.folderInfo.classList.remove("ok");
            }
        } catch {
            this.connect();
        } finally {
            this.picking = false;
            this.browseBtn.disabled = false;
            this.browseBtn.textContent = "Browse…";
        }
    }

    // ---------------------------------------------------------------- AI provider and model

    private aiQuery(): string {
        let q = this.savedProvider ? "&provider=" + encodeURIComponent(this.savedProvider) : "";
        if (this.savedProvider && this.savedModel) q += "&model=" + encodeURIComponent(this.savedModel);
        return q;
    }

    private aiBody(): Record<string, string> {
        const b: Record<string, string> = {};
        if (this.savedProvider) b.provider = this.savedProvider;
        if (this.savedProvider && this.savedModel) b.model = this.savedModel;
        return b;
    }

    private applyProviders(p: Providers): void {
        this.providers = p && Array.isArray(p.providers) ? p : { active: "", providers: [] };
        const list = this.providers.providers;
        const active = list.find((x) => x.id === this.providers.active);
        // A provider saved in the report but no longer set up in the app: the app's choice is used.
        if (this.savedProvider && !list.some((x) => x.id === this.savedProvider)) {
            this.savedProvider = "";
            this.savedModel = "";
        }
        this.providerSelect.textContent = "";
        const def = h("option", "", `App setting${active ? ` (${active.label})` : ""}`);
        def.value = "";
        this.providerSelect.appendChild(def);
        for (const x of list) {
            const o = h("option", "", x.label);
            o.value = x.id;
            this.providerSelect.appendChild(o);
        }
        this.providerSelect.value = this.savedProvider;

        const cur = list.find((x) => x.id === (this.savedProvider || this.providers.active));
        this.modelSelect.textContent = "";
        const appModel = h("option", "", `App setting${cur && cur.model ? ` (${cur.model})` : " (default)"}`);
        appModel.value = "";
        this.modelSelect.appendChild(appModel);
        const models = (cur ? cur.models : []).filter((m) => m.id);
        if (this.savedModel && !models.some((m) => m.id === this.savedModel)) {
            models.unshift({ id: this.savedModel, label: this.savedModel });
        }
        for (const m of models) {
            const o = h("option", "", m.label && m.label !== m.id ? `${m.label} — ${m.id}` : m.id);
            o.value = m.id;
            this.modelSelect.appendChild(o);
        }
        this.modelSelect.value = this.savedProvider ? this.savedModel : "";
        // The model can be chosen once a provider is chosen (otherwise the app's provider and model are used).
        this.modelSelect.disabled = !this.savedProvider || !!this.jobId;
        this.providerSelect.disabled = !!this.jobId;
    }

    private setAi(provider: string, model: string): void {
        if (provider === this.savedProvider && model === this.savedModel) return;
        this.savedProvider = provider;
        this.savedModel = provider ? model : "";
        this.host.persistProperties({
            merge: [{ objectName: "connection", selector: null,
                properties: { aiProvider: this.savedProvider, aiModel: this.savedModel } }],
        });
        this.conversation = "";   // a conversation is bound to the model that wrote it
        this.refreshStatus();
    }

    // ---------------------------------------------------------------- UI helpers

    private iconButton(title: string, path: string): HTMLButtonElement {
        const b = h("button", "pbia-icon");
        b.title = title;
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg");
        svg.setAttribute("viewBox", "0 0 24 24");
        const p = document.createElementNS(ns, "path");
        p.setAttribute("d", path);
        svg.appendChild(p);
        b.appendChild(svg);
        return b;
    }

    private setMode(m: Mode): void {
        this.mode = m;
        this.input.placeholder = m.hint;
        this.chips.querySelectorAll(".pbia-chip").forEach((c) =>
            c.classList.toggle("active", (c as HTMLElement).dataset.mode === m.id));
        this.confirmBar.hidden = true;
        this.input.focus();
    }

    private nearBottom(): boolean {
        return this.log.scrollHeight - this.log.scrollTop - this.log.clientHeight < 80;
    }

    private scrollDown(force: boolean): void {
        if (force || this.nearBottom()) this.log.scrollTop = this.log.scrollHeight;
    }

    private addWelcome(): void {
        const w = h("div", "pbia-welcome");
        w.append(
            h("div", "pbia-big", "Ask about this report, or change it"),
            h("p", "pbia-help", "Pick a mode below. Question and Analyse change nothing. New page and Update edit the "
                + "report files: Power BI shows the result after you reopen the report."),
        );
        this.log.appendChild(w);
    }

    private newChat(): void {
        if (this.jobId) return;
        this.conversation = "";
        this.log.textContent = "";
        this.addWelcome();
        this.confirmBar.hidden = true;
        if (!this.connected) this.connect();
        else this.refreshStatus();
    }

    private setBusy(busy: boolean): void {
        if (!busy && this.connected) this.refreshStatus();   // Onboard may have finished: the modes change
        this.sendBtn.textContent = busy ? "Stop" : "Send";
        this.sendBtn.classList.toggle("pbia-stop", busy);
        this.sendBtn.title = busy ? "Stop the request" : "Send (Ctrl+Enter)";
        this.input.disabled = busy;
        this.folderInput.disabled = busy;
        this.browseBtn.disabled = busy;
        this.providerSelect.disabled = busy;
        this.modelSelect.disabled = busy || !this.savedProvider;
    }

    // ---------------------------------------------------------------- requests

    private onSendClick(): void {
        if (this.jobId) {
            this.call("POST", `/api/jobs/${this.jobId}/stop`, {}).catch(() => undefined);
            return;
        }
        const text = this.input.value.trim();
        if (!text && !this.mode.emptyOk) {
            this.input.focus();
            return;
        }
        if (this.mode.changes) {
            this.askConfirm(text);
            return;
        }
        this.send(text);
    }

    private askConfirm(text: string): void {
        this.confirmBar.textContent = "";
        const msg = h("div", "pbia-confirm-text");
        msg.append(
            h("b", "", "This changes the report files. "),
            document.createTextNode("Save your own work in Power BI first. When it is done, close the report "
                + "without saving and open it again to see the changes."),
        );
        const go = h("button", "pbia-btn pbia-primary", "Continue");
        go.onclick = () => { this.confirmBar.hidden = true; this.send(text); };
        const cancel = h("button", "pbia-btn", "Cancel");
        cancel.onclick = () => { this.confirmBar.hidden = true; };
        const btns = h("div", "pbia-confirm-btns");
        btns.append(cancel, go);
        this.confirmBar.append(msg, btns);
        this.confirmBar.hidden = false;
    }

    private async send(text: string): Promise<void> {
        const full = (this.mode.prefix + text).trim();
        const welcome = this.log.querySelector(".pbia-welcome");
        if (welcome) welcome.remove();

        const user = h("div", "pbia-msg pbia-user");
        if (this.mode.prefix) user.appendChild(h("span", "pbia-tag", this.mode.label));
        user.appendChild(document.createTextNode(text || this.mode.label));
        this.log.appendChild(user);
        const bot = h("div", "pbia-msg pbia-bot");
        bot.appendChild(this.statusLine("Sending…"));
        this.log.appendChild(bot);
        this.scrollDown(true);

        let r: Reply;
        try {
            r = await this.call("POST", "/api/ask", {
                text: full, conversation: this.conversation, project: this.savedProject,
                fields: this.fields, queries: this.queries, ...this.aiBody(),
            });
        } catch {
            this.renderError(bot, "PBI Assistant is not reachable. Is it still running?");
            this.connect();
            return;
        }
        if (r.status !== 200) {
            this.renderError(bot, r.body?.error || `Error ${r.status}`);
            this.refreshStatus();
            return;
        }
        this.input.value = "";
        this.conversation = r.body.conversation || "";
        this.jobId = r.body.job || "";
        this.setBusy(true);
        await this.follow(this.jobId, bot);
        this.jobId = "";
        this.setBusy(false);
        this.input.focus();
    }

    private async follow(id: string, bot: HTMLElement): Promise<void> {
        let version = -1;
        let failures = 0;
        while (this.jobId === id) {
            let r: Reply;
            try {
                r = await this.call("GET", `/api/jobs/${id}?v=${version}`);
                failures = 0;
            } catch {
                failures += 1;
                if (failures > 20) {
                    this.renderError(bot, "Lost the connection to PBI Assistant.");
                    this.connect();
                    return;
                }
                await sleep(1500);
                continue;
            }
            if (r.status !== 200) {
                this.renderError(bot, r.body?.error || `Error ${r.status}`);
                return;
            }
            const snap = r.body as unknown as Snapshot;
            version = snap.version;
            this.render(bot, snap);
            if (snap.done) return;
        }
    }

    private statusLine(text: string): HTMLElement {
        const s = h("div", "pbia-status");
        s.append(h("span", "pbia-spin"), document.createTextNode(text));
        return s;
    }

    private renderError(bot: HTMLElement, text: string): void {
        bot.textContent = "";
        bot.appendChild(h("div", "pbia-error", text));
        this.scrollDown(true);
    }

    private render(bot: HTMLElement, s: Snapshot): void {
        const stick = this.nearBottom();
        bot.textContent = "";
        for (const it of s.items) {
            if (it.type === "text") {
                const d = h("div", "pbia-md");
                const doc = new DOMParser().parseFromString(it.html || "", "text/html");
                safeCopy(doc.body, d);
                bot.appendChild(d);
            } else {
                const st = h("div", `pbia-step ${it.state}${it.agent ? " agent" : ""}`);
                st.appendChild(it.state === "run" ? h("span", "pbia-spin") : h("span", "pbia-mark", it.state === "ok" ? "✓" : "✗"));
                st.appendChild(h("span", "", it.label || ""));
                if (it.sub) st.appendChild(h("span", "pbia-sub", `· ${it.sub}`));
                if (it.detail) st.appendChild(h("span", "pbia-sub", `· ${it.detail}`));
                bot.appendChild(st);
            }
        }
        if (!s.done) {
            bot.appendChild(this.statusLine(`${s.status || "Working…"}  ${Math.round(s.elapsed)} s`));
        } else {
            let foot: string;
            if (s.stopped) foot = "Stopped.";
            else if (!s.ok) foot = s.error || "The request failed.";
            else foot = `Done in ${Math.round(s.elapsed)} s${s.cost ? ` · $${s.cost.toFixed(2)}` : ""}`
                + (s.tokens ? ` · ${kTok(s.tokens.input)} in · ${kTok(s.tokens.output)} out` : "");
            if (s.provider) foot += ` · ${s.provider}${s.model ? ` · ${s.model}` : ""}`;
            const footEl = h("div", s.ok ? "pbia-foot" : "pbia-foot pbia-error", foot);
            bot.appendChild(footEl);
            const c = s.chat;
            if (c && c.runs) {
                // Total of this conversation; hover for each model.
                const line = h("div", "pbia-foot", `This chat (${c.runs} request${c.runs > 1 ? "s" : ""}): `
                    + `${c.cost != null ? money(c.cost) + (c.unpriced.length ? "+" : "") + " · " : ""}`
                    + `${kTok(c.input)} in · ${kTok(c.output)} out`);
                line.title = c.models.map((m) => `${m.model}: ${money(m.cost)} · ${kTok(m.input)} in · ${kTok(m.output)} out`)
                    .join("\n") + (c.unpriced.length ? "\nNo price set in PBI Assistant for: " + c.unpriced.join(", ") : "");
                bot.appendChild(line);
            }
        }
        if (stick) this.scrollDown(true);
    }
}
