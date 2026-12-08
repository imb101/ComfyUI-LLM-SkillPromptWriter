import { app } from "../../scripts/app.js";

const post = (path, body) =>
    fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
    }).then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        return data;
    });

app.registerExtension({
    name: "LLMSkillPromptWriter.Connection",
    async nodeCreated(node) {
        if (node.comfyClass !== "LLMSkillPromptWriter") return;

        const widget = (name) => node.widgets.find((w) => w.name === name);
        const serverUrl = widget("server_url");
        const apiKey = widget("api_key");
        const llmModel = widget("llm_model");

        const toast = (severity, title, text) =>
            app.extensionManager.toast.add({ severity, summary: title, detail: text, life: 4000 });

        node.addWidget("button", "Connect", null, () => {
            post("/llm_skill_prompt_writer/connect", {
                server_url: serverUrl.value,
                api_key: apiKey.value,
            }).then((data) => {
                // Repopulate the model dropdown from the server's /v1/models.
                llmModel.options.values = ["", ...data.models];
                llmModel.value = "";
                node.setDirtyCanvas(true, true);
                toast("success", "LLM server connected", `${data.models.length} models available.`);
            }).catch((error) => {
                toast("error", "LLM connect failed", String(error.message || error));
            });
        });

        node.addWidget("button", "Test", null, () => {
            post("/llm_skill_prompt_writer/test", {
                server_url: serverUrl.value,
                api_key: apiKey.value,
                llm_model: llmModel.value,
            }).then((data) => {
                toast("success", "LLM test passed", `Server replied: "${data.reply}"`);
            }).catch((error) => {
                toast("error", "LLM test failed", String(error.message || error));
            });
        });
    },
});