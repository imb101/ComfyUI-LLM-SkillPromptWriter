import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NODE_NAME = "PromptLibPrompt";
const NEW_PROMPT = "(new prompt)";
const NO_VERSION = "(none)";

const versionLabel = (n) => `v${n}`;
const versionNumber = (label) => parseInt(String(label).replace(/^v/, ""), 10);

/** Find a widget by name. */
function widget(node, name) {
    return node.widgets?.find((w) => w.name === name);
}

/** Replace a combo's options, keeping its current value selectable. */
function setOptions(widget, values) {
    if (!widget) return;
    const list = [...values];
    if (widget.value != null && !list.includes(widget.value)) {
        list.push(widget.value);
    }
    widget.options = widget.options || {};
    widget.options.values = list;
}

async function fetchJson(path) {
    try {
        const res = await api.fetchApi(path);
        if (!res.ok) return null;
        return await res.json();
    } catch (err) {
        console.error("[PromptLib]", path, err);
        return null;
    }
}

/** The keyword currently narrowing both dropdowns, "" when unfiltered. */
function searchTerm(node) {
    return String(widget(node, "search")?.value ?? "").trim();
}

/** Build a query string, dropping the keyword entirely when it is empty. */
function url(path, params) {
    const search = new URLSearchParams(
        Object.entries(params).filter(([, value]) => value),
    ).toString();
    return search ? `${path}?${search}` : path;
}

const fetchPrompts = async (term) =>
    (await fetchJson(url("/promptlib/prompts", { q: term })))?.prompts ?? [];

const fetchVersions = async (name, term) =>
    (await fetchJson(url("/promptlib/versions", { name, q: term })))?.versions ?? [];

/**
 * Refresh the list of saved prompt names, narrowed to the search keyword.
 *
 * Only the dropdown's options are touched, never its value: this runs
 * asynchronously and may land after a workflow has restored its own value, and
 * a prompt that the keyword filters out should still stay selected.
 */
async function refreshPromptList(node) {
    const state = node._promptlib;
    const token = (state.listToken = (state.listToken || 0) + 1);
    const prompts = await fetchPrompts(searchTerm(node));
    // A response for an earlier keyword must not overwrite a later one.
    if (token !== state.listToken) return prompts;
    state.prompts = prompts;
    setOptions(widget(node, "saved_prompt"), [NEW_PROMPT, ...prompts.map((p) => p.name)]);
    node.setDirtyCanvas(true, true);
    return prompts;
}

/**
 * Load the versions of `name` into the version dropdown.
 *
 * Only versions whose text contains the search keyword are listed; a prompt
 * that matched on its name alone keeps all of its versions.
 *
 * `applyText` fills the text box from the selected version — off when we are
 * only re-syncing the dropdown, so a workflow's own saved text survives.
 */
async function loadVersions(
    node,
    name,
    { applyText = false, select = null, keepValue = false } = {},
) {
    const versionWidget = widget(node, "version");
    const state = node._promptlib;
    const token = (state.versionToken = (state.versionToken || 0) + 1);
    const versions = name ? await fetchVersions(name, searchTerm(node)) : [];
    if (token !== state.versionToken) return versions;
    state.versions = versions;
    state.loadedFor = name;

    if (!versions.length) {
        if (versionWidget) {
            versionWidget.options = { ...(versionWidget.options || {}), values: [NO_VERSION] };
            versionWidget.value = NO_VERSION;
        }
        node.setDirtyCanvas(true, true);
        return versions;
    }

    const labels = versions.map((v) => versionLabel(v.version));
    const wanted = select != null ? versionLabel(select) : null;
    if (versionWidget) {
        const current = versionWidget.value;
        // A version the caller explicitly wants selected has to stay listed
        // even when the keyword filtered it out — likewise, with `keepValue`,
        // the version already loaded into the text box.
        const pin = wanted ?? (keepValue && current !== NO_VERSION ? current : null);
        if (pin && !labels.includes(pin)) {
            labels.push(pin);
            labels.sort((a, b) => versionNumber(a) - versionNumber(b));
        }
        versionWidget.options = { ...(versionWidget.options || {}), values: labels };
        if (wanted) {
            versionWidget.value = wanted;
        } else if (!labels.includes(current)) {
            // Default to the newest version.
            versionWidget.value = labels[labels.length - 1];
        }
    }

    if (applyText) applySelectedVersion(node);
    node.setDirtyCanvas(true, true);
    return versions;
}

/**
 * Re-filter both dropdowns against the current search keyword.
 *
 * Debounced, because the text widget fires on every keystroke. Neither the
 * selected prompt nor the loaded text is touched — searching only changes what
 * the dropdowns offer.
 */
function applySearch(node) {
    const state = node._promptlib;
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(async () => {
        await refreshPromptList(node);

        const selected = widget(node, "saved_prompt")?.value;
        const name =
            selected && selected !== NEW_PROMPT
                ? selected
                : widget(node, "prompt_name")?.value;
        if (name) await loadVersions(node, name, { keepValue: true });
    }, 200);
}

/** Copy the currently selected version's text into the text box. */
function applySelectedVersion(node) {
    const versionWidget = widget(node, "version");
    const textWidget = widget(node, "prompt_text");
    if (!versionWidget || !textWidget) return;

    const num = versionNumber(versionWidget.value);
    const match = node._promptlib.versions.find((v) => v.version === num);
    if (match) {
        textWidget.value = match.text;
        node.setDirtyCanvas(true, true);
    }
}

/**
 * Add the search box as the node's first widget.
 *
 * It is deliberately not part of the node's declared inputs: `serialize:false`
 * keeps it out of both the saved workflow and the prompt sent to the backend,
 * so typing a keyword cannot invalidate the node's cache and re-run the graph
 * downstream of it.
 */
function addSearchWidget(node, onSearch) {
    const searchWidget = node.addWidget("text", "search", "", onSearch, {
        serialize: false,
        tooltip:
            "Narrow the two dropdowns below to prompts and versions " +
            "containing this keyword. Leave empty to show everything.",
    });
    // `options.serialize` keeps it out of the prompt; the widget's own
    // `serialize` keeps it out of the workflow's positional widgets_values, so
    // moving it to the front cannot shift the other widgets' saved values.
    searchWidget.serialize = false;
    node.widgets.splice(node.widgets.indexOf(searchWidget), 1);
    node.widgets.unshift(searchWidget);
    node._widgetSlotsDirty = true;
    return searchWidget;
}

/** Chain onto a widget's existing callback rather than replacing it. */
function onChange(widget, handler) {
    if (!widget) return;
    const original = widget.callback;
    widget.callback = function (...args) {
        const result = original?.apply(this, args);
        try {
            handler(...args);
        } catch (err) {
            console.error("[PromptLib] widget callback failed", err);
        }
        return result;
    };
}

app.registerExtension({
    name: "promptlib.PromptLibrary",

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE_NAME) return;

        const onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const result = onNodeCreated?.apply(this, arguments);
            const node = this;
            node._promptlib = { prompts: [], versions: [], loadedFor: null };

            addSearchWidget(node, () => applySearch(node));

            onChange(widget(node, "saved_prompt"), async (value) => {
                const nameWidget = widget(node, "prompt_name");
                const textWidget = widget(node, "prompt_text");

                if (!value || value === NEW_PROMPT) {
                    if (nameWidget) nameWidget.value = "";
                    if (textWidget) textWidget.value = "";
                    await loadVersions(node, null);
                    return;
                }
                if (nameWidget) nameWidget.value = value;
                await loadVersions(node, value, { applyText: true });
            });

            onChange(widget(node, "version"), () => applySelectedVersion(node));

            // Populate the dropdowns. Deferred so it cannot race a workflow
            // load that is about to restore this node's widget values.
            requestAnimationFrame(async () => {
                await refreshPromptList(node);
                const selected = widget(node, "saved_prompt")?.value;
                const name = selected && selected !== NEW_PROMPT
                    ? selected
                    : widget(node, "prompt_name")?.value;
                if (name) await loadVersions(node, name);
            });

            return result;
        };

        const getExtraMenuOptions = nodeType.prototype.getExtraMenuOptions;
        nodeType.prototype.getExtraMenuOptions = function (canvas, options) {
            const result = getExtraMenuOptions?.apply(this, arguments);
            const node = this;
            if (!Array.isArray(options)) return result;
            options.unshift({
                content: "Refresh prompt library",
                callback: async () => {
                    await refreshPromptList(node);
                    const name = widget(node, "prompt_name")?.value;
                    if (name) await loadVersions(node, name);
                },
            });
            return result;
        };
    },

    setup() {
        // After a run, the backend reports the version it just saved.
        api.addEventListener("executed", async ({ detail }) => {
            const status = detail?.output?.promptlib?.[0];
            if (!status?.name) return;

            const graph = app.graph;
            const node =
                graph?.getNodeById?.(detail.node) ??
                graph?.getNodeById?.(Number(detail.node));
            if (!node) return;
            if (node.comfyClass !== NODE_NAME && node.type !== NODE_NAME) return;

            // Select first, refresh second: `setOptions` keeps the current
            // value listed, so a prompt the search keyword excludes still shows
            // up as the selection it just became.
            const savedWidget = widget(node, "saved_prompt");
            if (savedWidget) savedWidget.value = status.name;
            await refreshPromptList(node);
            await loadVersions(node, status.name, { select: status.version });
        });
    },
});
